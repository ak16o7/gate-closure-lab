# Desk memo: five findings

For heads of intraday desks and battery optimisers. Each finding gives the trading implication, its size with a 95% day-block bootstrap interval, N and window, and the caveat that matters most. Generated from `reports/results.json`; details in the reports linked from the [README](../README.md).

### 1. Naive fills inflate a battery's intraday value

- **Finding.** Filling every order at the window VWAP, with no size limit, reports far more value than paying the spread and impact on a participation-capped share of the tape.
- **Trading implication.** Any continuous-intraday business case for a battery should state its fill model; without one, discount the intraday uplift heavily.
- **Size.** B2 - B3 = 52.1k €/MW/yr (95% CI 49.4k to 55.0k; N = 345 delivery days, 2025-10-01 to 2026-09-10); naive fills report 58.8% more than taker fills.
- **Caveat.** Every fill model is an assumption about orders the data does not show: OMIE publishes trades, not the order book.

### 2. The continuous market still pays after realistic execution

- **Finding.** Re-optimising every 15 minutes on top of the day-ahead schedule, paying the half-spread, impact and fees and taking at most 10% of the tape's volume per step, earns more than the day-ahead schedule alone.
- **Trading implication.** Keep a battery's day-ahead schedule open to the continuous market; the value is in re-optimising, not in forecasting the price.
- **Size.** B3 - B0 = 22.4k €/MW/yr (95% CI 20.9k to 23.9k; N = 345 delivery days, 2025-10-01 to 2026-09-10).
- **Caveat.** The exchange fee is a placeholder (no primary source found) and residual imbalance is settled at a proxy, not at ESIOS imbalance prices; see the backtest sensitivities.

### 3. Liquidity and price risk peak in the last hour before gate closure

- **Finding.** Volume crowds into the last hour before gate closure, and 5-minute price moves are largest there.
- **Trading implication.** Plan to trade late for size but price the risk: moves grow as volume arrives, so urgency should be a function of minutes to gate closure.
- **Size.** Share of volume in the last 60 min: 34.2% (95% CI 33.7% to 34.7%; N = 539 delivery days, 2025-03-19 to 2026-09-10). Mean |5-min VWAP change|, last 30 min: 5.27 €/MWh (95% CI 5.11 to 5.45); 240-360 min out: 2.97 €/MWh (95% CI 2.87 to 3.06).
- **Caveat.** Spain closes in hourly rounds, 60 to 105 minutes before delivery; the clock is minutes to gate closure, not to delivery.

### 4. The price path does not predict the late price

- **Finding.** Walk-forward by month, recent VWAP and drift explain almost none of the move to ID3_gct at any decision time.
- **Trading implication.** The intraday edge is information (forecast updates, flows) and flexibility, not charting the price; do not pay for a price-path model.
- **Size.** Best out-of-sample R², at 360 min before gate closure: 0.024 (95% CI -0.015 to 0.064; N = 498 delivery days, 2025-05-01 to 2026-09-10).
- **Caveat.** A linear model on price features only; fundamentals (ESIOS forecast revisions) need a token this run did not have.

### 5. Cross-border flow is informed; solar selling is not

- **Finding.** 15 minutes after a trade, the price has moved toward cross-border counterparties and against solar units that sold.
- **Trading implication.** Quote tighter to solar flow and wider, or skewed, to cross-border flow near gate closure.
- **Size.** Foreign counterparties via SIDC (hypothesis): +0.84 €/MWh (95% CI +0.76 to +0.92; N = 539 delivery days, 2025-03-19 to 2026-09-10). Solar units selling: -0.86 €/MWh (95% CI -1.03 to -0.71; N = 539 delivery days, 2025-03-19 to 2026-09-10).
- **Caveat.** Foreign means a blank side in OMIE's file, a hypothesis; markouts are gross of costs and defined only where the contract trades near t + h.
