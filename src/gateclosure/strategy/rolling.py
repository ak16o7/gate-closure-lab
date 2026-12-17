"""One delivery day of one benchmark: day-ahead intrinsic, auction legs, continuous rolling
intrinsic with a fill model, perfect foresight, then settlement.

The battery is dispatched in delivery order. Once a quarter-hour's gate closes its position is
final, and the battery's charge and discharge for it follow from that position and the state of
charge the quarter-hours before it leave (`quarter_hour_dispatch`). The quarter-hour is then
locked in the LP, so every later plan starts from what the battery actually did.

Every trade goes through the Ledger (one row per trade), so the day can be reconciled: cash
from the trade rows equals the running cash, and the physical schedule equals the net position
plus the residual imbalance, contract by contract.
"""

import datetime as dt
import math
from dataclasses import dataclass, field, replace

import numpy as np
from numpy.typing import NDArray

from gateclosure.execution.fills import BUY, SELL, TAKER_PRICES, Order, execute
from gateclosure.replay.day import DayInput, FloatArray
from gateclosure.replay.state import MarketState, bucket_index, halted
from gateclosure.strategy.bess_lp import BessLp, Plan
from gateclosure.strategy.config import AssetConfig, BacktestConfig

EPS_MWH = 1e-7
BoolArray = NDArray[np.bool_]
AUCTIONS = ("IDA1", "IDA2", "IDA3")
KINDS = ("day_ahead", "auctions", "continuous", "perfect_foresight")
# How a continuous variant's decisions price an open position: the LP penalty (imbalance only
# where nothing else is feasible) or its expected cost (DayInput.imbalance_*_premium).
IMBALANCE_MODES = ("penalty", "expected")


@dataclass(frozen=True)
class Variant:
    """A benchmark run: B0..B5 or a sensitivity of one of them."""

    name: str
    kind: str
    asset: AssetConfig
    fill_model: str = ""
    participation_cap: float = 0.10
    step_minutes: int = 15
    imbalance: str = "penalty"
    spread_scale: float = 1.0  # multiplies the estimated half-spread (a sensitivity)
    taker_price: str = "mark"  # what a taker fill is priced from (FillConfig.taker_price)

    def __post_init__(self) -> None:
        if self.taker_price not in TAKER_PRICES:
            raise ValueError(f"unknown taker price {self.taker_price!r}")
        if not (math.isfinite(self.spread_scale) and self.spread_scale > 0):
            raise ValueError("spread_scale must be a positive number")
        if self.kind not in KINDS:
            raise ValueError(f"unknown kind {self.kind!r}")
        if self.imbalance not in IMBALANCE_MODES:
            raise ValueError(f"unknown imbalance mode {self.imbalance!r}")
        if self.imbalance != "penalty" and self.kind != "continuous":
            raise ValueError("only a continuous variant can price imbalance at its expected cost")
        if self.kind == "continuous" and not self.fill_model:
            raise ValueError("a continuous variant needs a fill model")


@dataclass
class Ledger:
    n: int
    rows: list[tuple[str, int, int, float, float, float]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.sold = np.zeros(self.n)
        self.bought = np.zeros(self.n)
        self.cash = np.zeros(self.n)
        self.fees = np.zeros(self.n)

    @property
    def position(self) -> FloatArray:
        """Net sold energy per contract, MWh (positive: the asset must deliver)."""
        return self.sold - self.bought

    def trade(self, market: str, k: int, side: int, qty: float, price: float, fee: float) -> None:
        if qty <= 0:
            return
        if side == SELL:
            self.sold[k] += qty
            self.cash[k] += price * qty
        else:
            self.bought[k] += qty
            self.cash[k] -= price * qty
        self.fees[k] += fee * qty
        self.rows.append((market, k, side, qty, price, fee))

    def take_plan(self, market: str, plan: Plan, prices: FloatArray, fee: float) -> None:
        for k in np.flatnonzero(plan.sell_mwh > EPS_MWH):
            self.trade(market, int(k), SELL, float(plan.sell_mwh[k]), float(prices[k]), fee)
        for k in np.flatnonzero(plan.buy_mwh > EPS_MWH):
            self.trade(market, int(k), BUY, float(plan.buy_mwh[k]), float(prices[k]), fee)


@dataclass(frozen=True)
class DayResult:
    variant: str
    day: dt.date
    pnl_eur: float
    cash_eur: float
    fees_eur: float
    operator_fee_eur: float
    degradation_eur: float
    imbalance_cost_eur: float
    imbalance_mwh: float
    imbalance_proxy_mwh: float  # part of imbalance_mwh settled at the proxy
    # Imbalance cost against closing at the late price (ID1_gct, else day-ahead): what the
    # residual imbalance cost beyond its value at that price, EUR.
    imbalance_vs_late_eur: float
    # The same, as the decisions expected it (premiums x MWh). 0 without premiums.
    imbalance_expected_eur: float
    discharge_mwh: float
    cycles: float
    traded_mwh: float  # continuous or auction trades after day-ahead, both sides
    orders: int
    ordered_mwh: float
    slippage_eur: float  # fill price against the mark at decision time
    # Fills against the trades that followed (ex post): see ExecutionLog.
    fill_vs_window_eur: float
    fill_window_mwh: float
    fill_vs_late_eur: float
    fill_late_mwh: float
    bucket_filled_mwh: tuple[float, ...]
    bucket_slippage_eur: tuple[float, ...]
    priced_cells: int
    roll_cells: int
    accounting_error_eur: float
    schedule_error_mwh: float
    # Stored energy at the end of the day above (+) or below (-) the terminal state of charge,
    # MWh, and its value as grid energy (`end_of_day_value`, part of pnl_eur).
    end_soc_gap_mwh: float = 0.0
    end_soc_value_eur: float = 0.0
    detail: dict[str, object] | None = None


def trade_limit(asset: AssetConfig, dt_hours: float) -> float:
    """Largest trade in one contract that can matter: a swing from full charge to full
    discharge, twice over to absorb any earlier imbalance."""
    return 4.0 * asset.power_mw * dt_hours


def new_lp(day: DayInput, asset: AssetConfig, cfg: BacktestConfig) -> BessLp:
    return BessLp(
        asset,
        day.n_contracts,
        day.period_hours,
        degradation_eur_per_mwh=asset.degradation_eur_per_mwh_discharged,
        imbalance_penalty_eur_mwh=cfg.strategy.imbalance_penalty_eur_mwh,
        terminal_penalty_eur_mwh=cfg.strategy.terminal_soc_penalty_eur_mwh,
    )


def quarter_hour_dispatch(
    asset: AssetConfig,
    dt_hours: float,
    soc_mwh: float,
    position_mwh: float,
    drawn_mwh: float = 0.0,
) -> tuple[float, float]:
    """Charge and discharge (MW) for one quarter-hour with a final position (net sold, MWh).

    The battery delivers the position as exactly as its power, state of charge and what is
    left of the day's cycle budget allow (drawn_mwh: energy drawn from the cells so far), with
    the least energy lost. It switches direction within the quarter-hour (charge + discharge
    <= power) only to absorb energy it has no room to store. Whatever it cannot deliver or
    absorb is imbalance.
    """
    eta, p, e = asset.one_way_efficiency, asset.power_mw, asset.energy_mwh
    room_up = max(asset.soc_max_share * e - soc_mwh, 0.0) / dt_hours  # MW of storage left
    room_down = max(soc_mwh - asset.soc_min_share * e, 0.0) / dt_hours
    # Discharge (MW) the cycle budget still allows: discharging d MW draws dt d / eta.
    budget = max(asset.max_cycles_per_day * e - drawn_mwh, 0.0) * eta / dt_hours
    want = position_mwh / dt_hours
    if want >= 0:
        return 0.0, min(want, p, room_down * eta, budget)
    need = -want
    if need <= min(p, room_up / eta):
        return need, 0.0
    if room_up / eta >= p:  # power, not room, is the limit: switching cannot help
        return p, 0.0
    # Charge and discharge within the quarter-hour: the net import grows while the state of
    # charge rises by at most room_up. The most it can absorb uses the full power, and the
    # discharge it needs must fit in the cycle budget.
    corner = (room_up + p / eta) / (eta + 1.0 / eta)
    net = min(need, 2.0 * corner - p, room_up / eta + budget * (1.0 / eta**2 - 1.0))
    discharge = max(0.0, (eta * net - room_up) / (1.0 / eta - eta))
    return net + discharge, discharge


@dataclass
class Battery:
    """The physical battery during the day: its state of charge, and the energy drawn from its
    cells (the cycle count), after the quarter-hours locked so far."""

    asset: AssetConfig
    soc_mwh: float
    drawn_mwh: float = 0.0

    @classmethod
    def at_start(cls, asset: AssetConfig) -> "Battery":
        return cls(asset, asset.initial_soc_share * asset.energy_mwh)


def close_gates(lp: BessLp, battery: Battery, day: DayInput, ledger: Ledger, t_us: float) -> bool:
    """Dispatch and lock, in delivery order, every quarter-hour whose gate has closed by t.
    Returns whether any was locked."""
    eta, dt_h = battery.asset.one_way_efficiency, day.period_hours
    locked = False
    while lp.locked < day.n_contracts and day.gct_us[lp.locked] <= t_us:
        j = lp.locked
        position = float(ledger.position[j])
        charge, discharge = quarter_hour_dispatch(
            battery.asset, dt_h, battery.soc_mwh, position, battery.drawn_mwh
        )
        charge, discharge = lp.lock(j, charge, discharge, position)
        battery.soc_mwh += eta * dt_h * charge - dt_h * discharge / eta
        battery.drawn_mwh += dt_h * discharge / eta
        locked = True
    return locked


def trade_at_prices(
    lp: BessLp, ledger: Ledger, market: str, prices: FloatArray, asset: AssetConfig, dt_hours: float
) -> None:
    """Price-taking re-optimisation at known prices (NaN = not tradable), fees on both sides."""
    tradable = np.isfinite(prices)
    if not tradable.any():
        return
    fee = asset.fee_eur_mwh_per_side
    p = np.where(tradable, prices, 0.0)
    plan = lp.solve(
        position_mwh=ledger.position,
        buy_price=p + fee,
        sell_price=p - fee,
        trade_limit_mwh=np.where(tradable, trade_limit(asset, dt_hours), 0.0),
    )
    ledger.take_plan(market, plan, p, fee)


def tradable_now(day: DayInput, state: MarketState, s: int, cfg: BacktestConfig) -> BoolArray:
    """Contracts that may be traded at step s: before gate closure, a fresh mark, and a
    half-spread and sigma estimate (Roll or fallback)."""
    t = int(state.steps_us[s])
    mask: BoolArray = (
        (day.gct_us > t)
        & (state.mark_age_min[s] <= cfg.mark.max_mark_age_minutes)
        & np.isfinite(state.half_spread[s])
        & np.isfinite(state.sigma[s])
    )
    return mask


def decide(
    lp: BessLp,
    day: DayInput,
    state: MarketState,
    s: int,
    position: FloatArray,
    asset: AssetConfig,
    cfg: BacktestConfig,
    hold: bool,
    notrade_objective: float | None,
    expected: tuple[FloatArray, FloatArray] | None = None,
) -> tuple[list[Order], float | None]:
    """Orders at step s, from the market state at t (trades before t) and current positions.

    Returns the orders and the objective of holding the current positions (cached by the
    caller until a fill changes them). With `expected` (premiums of staying short and long,
    per contract), an open position is priced at the mark plus or minus its premium instead
    of the penalty. The marks move every step, so nothing is cached then.
    """
    t = int(state.steps_us[s])
    if hold or t < day.open_us:
        return [], notrade_objective
    half, sigma, mark = state.half_spread[s], state.sigma[s], state.mark[s]
    tradable = tradable_now(day, state, s, cfg)
    if not tradable.any():
        return [], notrade_objective
    if expected is not None:
        base = np.where(np.isfinite(mark), mark, day.da_price)
        short_premium, long_premium = expected
        lp.set_imbalance_prices(base + short_premium, base - long_premium)
        notrade_objective = None
    cost = np.where(tradable, half, 0.0) + asset.fee_eur_mwh_per_side
    m = np.where(tradable, mark, 0.0)
    plan = lp.solve(
        position_mwh=position,
        buy_price=m + cost,
        sell_price=m - cost,
        trade_limit_mwh=np.where(tradable, trade_limit(asset, day.period_hours), 0.0),
    )
    if notrade_objective is None:
        notrade_objective = lp.dispatch(position).objective_eur
    if notrade_objective - plan.objective_eur <= cfg.strategy.hysteresis_eur:
        return [], notrade_objective
    net = plan.sell_mwh - plan.buy_mwh
    step_mw = asset.min_order_mw
    orders = []
    for k in np.flatnonzero(tradable):
        qty_mw = math.floor(abs(float(net[k])) / day.period_hours / step_mw + 1e-9) * step_mw
        if qty_mw < step_mw - 1e-12:
            continue
        orders.append(
            Order(
                contract=int(k),
                side=SELL if net[k] > 0 else BUY,
                qty_mwh=qty_mw * day.period_hours,
                mark=float(mark[k]),
                half_spread=float(half[k]),
                sigma=float(sigma[k]),
                minutes_to_gct=float(state.minutes_to_gct[s, k]),
                last=float(state.last_price[s, k]),
            )
        )
    return orders, notrade_objective


@dataclass
class ExecutionLog:
    n_buckets: int
    orders: int = 0
    ordered_mwh: float = 0.0
    slippage_eur: float = 0.0
    # Ex post, never a decision input: side x (reference - fill price) x MWh, against the VWAP
    # of the trades printed in the fill window and against the contract's ID1_gct.
    vs_window_eur: float = 0.0
    window_mwh: float = 0.0
    vs_late_eur: float = 0.0
    late_mwh: float = 0.0
    priced_cells: int = 0  # tradable contract-steps
    roll_cells: int = 0  # of which the half-spread came from Roll
    records: list[dict[str, float | int | str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.bucket_filled = np.zeros(self.n_buckets)
        self.bucket_slippage = np.zeros(self.n_buckets)


def continuous(
    lp: BessLp,
    day: DayInput,
    state: MarketState,
    ledger: Ledger,
    battery: Battery,
    variant: Variant,
    cfg: BacktestConfig,
    log: ExecutionLog,
    *,
    keep_records: bool = False,
) -> None:
    asset = variant.asset
    fee = asset.fee_eur_mwh_per_side
    if variant.spread_scale != 1.0:
        state = replace(state, half_spread=state.half_spread * variant.spread_scale)
    hold = halted(day, state.steps_us)
    edges = cfg.report.fill_bucket_edges_minutes
    notrade: float | None = None
    expected = None
    short_p, long_p = day.imbalance_short_premium, day.imbalance_long_premium
    if variant.imbalance == "expected" and short_p is not None and long_p is not None:
        # A day without an estimate (no earlier published prices) is traded like B3:
        # with nothing to price an open position at, it closes every position it can.
        expected = (short_p, long_p)
    for s in range(state.n_steps):
        if close_gates(lp, battery, day, ledger, int(state.steps_us[s])):
            notrade = None  # the LP changed: the cached no-trade objective is stale
        if not hold[s] and state.steps_us[s] >= day.open_us:
            live = tradable_now(day, state, s, cfg)
            log.priced_cells += int(live.sum())
            log.roll_cells += int((live & state.roll_defined[s]).sum())
        orders, notrade = decide(
            lp, day, state, s, ledger.position, asset, cfg, bool(hold[s]), notrade, expected
        )
        filled_any = False
        for order in orders:
            k = order.contract
            window = slice(int(state.win_lo[s, k]), int(state.win_hi[s, k]))
            prices, energies = day.trade_price[window], day.trade_energy[window]
            fill = execute(
                variant.fill_model,
                order,
                prices,
                energies,
                cap=variant.participation_cap,
                kappa=cfg.fills.impact_kappa,
                switch_minutes=cfg.fills.hybrid_switch_minutes,
                taker_price=variant.taker_price,
            )
            log.orders += 1
            log.ordered_mwh += order.qty_mwh
            if fill.qty_mwh > 0:
                slip = order.side * (fill.price - order.mark) * fill.qty_mwh
                # By when the order was sent, upper edge included: an order sent 60 min
                # before gate closure fills in the last hour and counts in 30-60.
                lead = np.array([order.minutes_to_gct])
                b = int(bucket_index(lead, edges, upper_closed=True)[0])
                log.slippage_eur += slip
                log.bucket_filled[b] += fill.qty_mwh
                log.bucket_slippage[b] += slip
                ledger.trade("continuous", k, order.side, fill.qty_mwh, fill.price, fee)
                filled_any = True
                window_volume = float(energies.sum())
                if window_volume > 0:
                    vwap = float(prices @ energies) / window_volume
                    log.vs_window_eur += order.side * (vwap - fill.price) * fill.qty_mwh
                    log.window_mwh += fill.qty_mwh
                late = float(day.id1_gct[k])
                if math.isfinite(late):
                    log.vs_late_eur += order.side * (late - fill.price) * fill.qty_mwh
                    log.late_mwh += fill.qty_mwh
            if keep_records:
                log.records.append(
                    {
                        "step_us": int(state.steps_us[s]),
                        "contract": k,
                        "side": order.side,
                        "ordered_mwh": order.qty_mwh,
                        "filled_mwh": fill.qty_mwh,
                        "price_eur_mwh": fill.price,
                        "mark_eur_mwh": order.mark,
                        "model": fill.model,
                    }
                )
        if filled_any:
            notrade = None


def imbalance_prices(
    day: DayInput, cfg: BacktestConfig
) -> tuple[FloatArray, FloatArray, FloatArray, FloatArray]:
    """Price paid per MWh short and received per MWh long, by contract, and where each is
    the proxy (1.0) rather than a published price (0.0).

    Published prices are used where the day carries them. The proxy fills the rest: a short
    pays max(day-ahead, ID1_gct) + premium, a long receives min(day-ahead, ID1_gct) - premium.
    """
    premium = cfg.settlement.imbalance_premium_eur_mwh
    ref = np.where(np.isfinite(day.id1_gct), day.id1_gct, day.da_price)
    short_price = np.maximum(day.da_price, ref) + premium
    long_price = np.minimum(day.da_price, ref) - premium
    short_proxy = np.ones_like(short_price)
    long_proxy = np.ones_like(long_price)
    if day.imbalance_short_price is not None:
        published = np.isfinite(day.imbalance_short_price)
        short_price = np.where(published, day.imbalance_short_price, short_price)
        short_proxy = np.where(published, 0.0, 1.0)
    if day.imbalance_long_price is not None:
        published = np.isfinite(day.imbalance_long_price)
        long_price = np.where(published, day.imbalance_long_price, long_price)
        long_proxy = np.where(published, 0.0, 1.0)
    return short_price, long_price, short_proxy, long_proxy


def end_of_day_price(day: DayInput, cfg: BacktestConfig) -> float:
    """EUR/MWh of grid energy at the end of the day."""
    if cfg.settlement.end_of_day_energy_price == "day_ahead_mean":
        return float(np.mean(day.da_price))
    raise ValueError(f"unknown end-of-day price {cfg.settlement.end_of_day_energy_price!r}")


def end_of_day_value(asset: AssetConfig, gap_mwh: float, price_eur_mwh: float) -> float:
    """Value of stored energy above (+) or below (-) the terminal state of charge, as the grid
    energy it stands for. A surplus would be sold after the discharge loss and pays
    degradation on the way out. A shortfall would be bought back, plus the charge loss."""
    eta = asset.one_way_efficiency
    if gap_mwh >= 0:
        return gap_mwh * eta * (price_eur_mwh - asset.degradation_eur_per_mwh_discharged)
    return gap_mwh * price_eur_mwh / eta


def settle(
    day: DayInput,
    ledger: Ledger,
    lp: BessLp,
    battery: Battery,
    asset: AssetConfig,
    cfg: BacktestConfig,
) -> tuple[Plan, dict[str, float]]:
    """Settle the day the battery delivered, quarter-hour by quarter-hour.

    Every quarter-hour is locked by now (`close_gates`), so the schedule below is the one the
    battery ran: it followed its positions as closely as it physically could, and imbalance is
    what it could not deliver or absorb. Energy stored above or below the terminal state of
    charge at the end of the day is valued as grid energy (`end_of_day_value`).
    """
    close_gates(lp, battery, day, ledger, math.inf)
    lp.set_imbalance_penalty()
    plan = lp.dispatch(ledger.position)
    dt_h = day.period_hours
    short_price, long_price, short_proxy, long_proxy = imbalance_prices(day, cfg)
    imbalance_cost = float(plan.short_mwh @ short_price - plan.long_mwh @ long_price)
    proxy_mwh = float(plan.short_mwh @ short_proxy + plan.long_mwh @ long_proxy)
    late = np.where(np.isfinite(day.id1_gct), day.id1_gct, day.da_price)
    vs_late = float(plan.short_mwh @ (short_price - late) + plan.long_mwh @ (late - long_price))
    expected = 0.0
    if day.imbalance_short_premium is not None and day.imbalance_long_premium is not None:
        expected = float(
            plan.short_mwh @ day.imbalance_short_premium
            + plan.long_mwh @ day.imbalance_long_premium
        )
    discharge = float(plan.discharge_mw.sum() * dt_h)
    degradation = asset.degradation_eur_per_mwh_discharged * discharge
    end_gap = battery.soc_mwh - asset.terminal_soc_share * asset.energy_mwh
    end_value = end_of_day_value(asset, end_gap, end_of_day_price(day, cfg))
    cash = float(ledger.cash.sum())
    fees = float(ledger.fees.sum())
    operator_fee = asset.operator_fee_eur_per_day(day.day)
    # Reconciliation: cash and fees recomputed from the trade rows, and the physical schedule
    # against the net position plus imbalance, contract by contract.
    row_cash = sum(
        price * qty * (1 if side == SELL else -1) for _, _, side, qty, price, _ in ledger.rows
    )
    row_fees = sum(qty * fee for *_, qty, _, fee in ledger.rows)
    delivered = dt_h * (plan.discharge_mw - plan.charge_mw)
    schedule_error = float(
        np.abs(delivered - ledger.position - (plan.long_mwh - plan.short_mwh)).max(initial=0.0)
    )
    return plan, {
        "cash_eur": cash,
        "fees_eur": fees,
        "operator_fee_eur": operator_fee,
        "degradation_eur": degradation,
        "imbalance_cost_eur": imbalance_cost,
        "imbalance_mwh": float(plan.long_mwh.sum() + plan.short_mwh.sum()),
        "imbalance_proxy_mwh": proxy_mwh,
        "imbalance_vs_late_eur": vs_late,
        "imbalance_expected_eur": expected,
        "discharge_mwh": discharge,
        "cycles": float(
            plan.discharge_mw.sum() * dt_h / asset.one_way_efficiency / asset.energy_mwh
        ),
        "end_soc_gap_mwh": end_gap,
        "end_soc_value_eur": end_value,
        "pnl_eur": cash - fees - operator_fee - degradation - imbalance_cost + end_value,
        "accounting_error_eur": abs(row_cash - cash) + abs(row_fees - fees),
        "schedule_error_mwh": schedule_error,
    }


def run_variant(
    day: DayInput,
    variant: Variant,
    cfg: BacktestConfig,
    state: MarketState | None = None,
    *,
    keep_records: bool = False,
) -> DayResult:
    asset = variant.asset
    lp = new_lp(day, asset, cfg)
    battery = Battery.at_start(asset)
    ledger = Ledger(day.n_contracts)
    log = ExecutionLog(len(cfg.report.fill_bucket_edges_minutes))
    if variant.kind == "perfect_foresight":
        prices = np.where(np.isfinite(day.id3_gct), day.id3_gct, day.da_price)
        trade_at_prices(lp, ledger, "perfect_foresight", prices, asset, day.period_hours)
    else:
        trade_at_prices(lp, ledger, "day_ahead", day.da_price, asset, day.period_hours)
    after_da = float(ledger.bought.sum() + ledger.sold.sum())
    if variant.kind == "auctions":
        for auction in AUCTIONS:
            if auction in day.ida_price:
                # Quarter-hours closed before the auction are delivered as they stand.
                close_gates(lp, battery, day, ledger, day.ida_time_us.get(auction, -math.inf))
                ida = day.ida_price[auction]
                trade_at_prices(lp, ledger, auction, ida, asset, day.period_hours)
    if variant.kind == "continuous":
        if state is None:
            raise ValueError("a continuous variant needs the market state")
        continuous(lp, day, state, ledger, battery, variant, cfg, log, keep_records=keep_records)
    plan, totals = settle(day, ledger, lp, battery, asset, cfg)
    traded = float(ledger.bought.sum() + ledger.sold.sum())
    detail = None
    if keep_records:
        detail = {
            "records": log.records,
            "soc_mwh": plan.soc_mwh.tolist(),
            "position_mwh": ledger.position.tolist(),
            "charge_mw": plan.charge_mw.tolist(),
            "discharge_mw": plan.discharge_mw.tolist(),
            "long_mwh": plan.long_mwh.tolist(),
            "short_mwh": plan.short_mwh.tolist(),
            # (market, contract, side, MWh, price, fee per MWh) for every trade of the day
            "trades": [list(row) for row in ledger.rows],
        }
    return DayResult(
        variant=variant.name,
        day=day.day,
        pnl_eur=totals["pnl_eur"],
        cash_eur=totals["cash_eur"],
        fees_eur=totals["fees_eur"],
        operator_fee_eur=totals["operator_fee_eur"],
        degradation_eur=totals["degradation_eur"],
        imbalance_cost_eur=totals["imbalance_cost_eur"],
        imbalance_mwh=totals["imbalance_mwh"],
        imbalance_proxy_mwh=totals["imbalance_proxy_mwh"],
        imbalance_vs_late_eur=totals["imbalance_vs_late_eur"],
        imbalance_expected_eur=totals["imbalance_expected_eur"],
        discharge_mwh=totals["discharge_mwh"],
        cycles=totals["cycles"],
        traded_mwh=traded - (0.0 if variant.kind == "perfect_foresight" else after_da),
        orders=log.orders,
        priced_cells=log.priced_cells,
        roll_cells=log.roll_cells,
        ordered_mwh=log.ordered_mwh,
        slippage_eur=log.slippage_eur,
        fill_vs_window_eur=log.vs_window_eur,
        fill_window_mwh=log.window_mwh,
        fill_vs_late_eur=log.vs_late_eur,
        fill_late_mwh=log.late_mwh,
        bucket_filled_mwh=tuple(float(v) for v in log.bucket_filled),
        bucket_slippage_eur=tuple(float(v) for v in log.bucket_slippage),
        accounting_error_eur=totals["accounting_error_eur"],
        schedule_error_mwh=totals["schedule_error_mwh"],
        end_soc_gap_mwh=totals["end_soc_gap_mwh"],
        end_soc_value_eur=totals["end_soc_value_eur"],
        detail=detail,
    )
