# Desk memo: six findings

For heads of intraday desks and battery optimisers. Each finding gives the trading implication, its size with a 95% day-block bootstrap interval, N and window, and the caveat that matters most. Generated from `reports/results.json`. Details in the reports linked from the [README](../README.md).

### 1. Naive fills inflate a battery's intraday value

- **Finding.** Filling every order at the window VWAP, with no size limit, reports far more value than paying the spread and impact on a participation-capped share of the tape.
- **Trading implication.** Any continuous-intraday business case for a battery should state its fill model. Without one, discount the intraday uplift heavily.
- **Size.** B2 - B3 = 55.1k €/MW/yr (95% CI 52.3k to 58.1k, N = 345 delivery days, 2025-10-01 to 2026-09-10). Naive fills report 61.0% more than taker fills.
- **Caveat.** Every fill model is an assumption about orders the data does not show: OMIE publishes trades, not the order book.

### 2. The continuous market pays, but most of the uplift depends on the fill price

- **Finding.** Re-optimising every 15 minutes on top of the day-ahead schedule, paying the half-spread, impact and fees and taking at most 10% of the tape's volume per step, earns more than the day-ahead schedule alone.
- **Trading implication.** Keep a battery's day-ahead schedule open to the continuous market, but do not book the uplift on one fill model. Priced from the trades in the window after the decision, it is less than half as large, and without order-book data neither price bounds what a real taker would get. Most of the modelled value needs fills close to the price the decision saw.
- **Size.** B3 - B0 = 24.0k €/MW/yr (95% CI 22.6k to 25.3k, N = 345 delivery days, 2025-10-01 to 2026-09-10). Fills priced from the last trade before the decision: 23.3k €/MW/yr (95% CI 21.9k to 24.8k). From the fill window's VWAP: 4.4k €/MW/yr (95% CI 3.5k to 5.4k). At 2 times the estimated half-spread: 18.6k €/MW/yr (95% CI 17.4k to 19.8k, N = 345 delivery days, 2025-10-01 to 2026-09-10).
- **Caveat.** With no order book the half-spread is an estimate, and the value rests on fills that end 1.39 €/MWh better than ID1_gct after costs. Trade data cannot split that into price reversion and bid-ask bounce. Residual imbalance is settled at REE's published imbalance prices (e·sios, 15-minute settlement periods).

### 3. Liquidity and price risk peak in the last hour before gate closure

- **Finding.** Volume crowds into the last hour before gate closure, and 5-minute price moves are largest there.
- **Trading implication.** Plan to trade late for size but price the risk: moves grow as volume arrives, so urgency should be a function of minutes to gate closure.
- **Size.** Share of volume in the last 60 min: 34.2% (95% CI 33.7% to 34.7%, N = 539 delivery days, 2025-03-19 to 2026-09-10). Mean |5-min VWAP change|, last 30 min: 5.27 €/MWh (95% CI 5.11 to 5.45). 240-360 min out: 2.97 €/MWh (95% CI 2.87 to 3.06).
- **Caveat.** Spain closes in hourly rounds, 60 to 105 minutes before delivery. The clock is minutes to gate closure, not to delivery.

### 4. The price path alone barely forecasts the late price

- **Finding.** Walk-forward by month, recent VWAP and drift explain almost none of the variance of the move to ID3_gct at any decision time.
- **Trading implication.** Do not expect a price-path model to forecast the late price, but do not read a small R² as no value either: a weak signal traded often and cheaply pays. B3's re-optimising fills end 1.39 €/MWh better than ID1_gct after costs. Judge such a model by its P&L after costs, not by R².
- **Size.** Best out-of-sample R², at 360 min before gate closure: 0.024 (95% CI -0.015 to 0.064, N = 498 delivery days, 2025-05-01 to 2026-09-10).
- **Caveat.** A linear model on price features only. REE's forecast revisions (demand, wind, solar, H+3 - D+1) explain only a small part of ID3_gct - DA: out-of-sample R² 3.3% (95% CI 1.3% to 5.2%, N = 284 delivery days, 2025-12-01 to 2026-09-10), and the H+3 forecast is made inside the ID3 window, so it explains the late price rather than predicting it (analytics report, section G).

### 5. Cross-border flow is informed. Solar selling is not

- **Finding.** 15 minutes after a trade, the price has moved toward cross-border counterparties and against solar units that sold.
- **Trading implication.** Quote tighter to solar flow and wider, or skewed, to cross-border flow near gate closure.
- **Size.** Counterparties outside MIBEL (via SIDC): +0.84 €/MWh (95% CI +0.76 to +0.92, N = 539 delivery days, 2025-03-19 to 2026-09-10). Solar units selling: -0.86 €/MWh (95% CI -1.03 to -0.71, N = 539 delivery days, 2025-03-19 to 2026-09-10).
- **Caveat.** Markouts are gross of costs and defined only where the contract trades near t + h. They say who gained, not why.

### 6. Missing gate closure is expensive on average, but not always

- **Finding.** Against closing in the last hour before gate closure (ID1_gct), a position left open into imbalance settlement paid more whether it was short or long. Staying open was still the cheaper choice in 32.9% (short) and 29.1% (long) of quarter-hours.
- **Trading implication.** Treat imbalance settlement as a costly outside option, not a free fallback: the deadline is hard, and the risk of being caught open sits in the tail (95th percentile 79.11 €/MWh short, 79.17 €/MWh long). A battery that leaves positions open whenever their expected imbalance cost looks smaller than closing them earns less than one that closes them (B3_EXP - B3 below), mostly through price moves before gate closure rather than the imbalance price itself.
- **Size.** Staying short: 14.33 €/MWh (95% CI 12.77 to 15.87, N = 345 delivery days, 2025-10-01 to 2026-09-10). Staying long: 17.54 €/MWh (95% CI 16.15 to 18.95, N = 345 delivery days, 2025-10-01 to 2026-09-10). B3_EXP - B3 = -1.7k €/MW/yr (95% CI -2.5k to -0.9k, N = 345 delivery days, 2025-10-01 to 2026-09-10).
- **Caveat.** Ex post: the imbalance price is not known at gate closure. Closing late also pays the half-spread and fees (B3 paid 1.69 €/MWh). Recent months' imbalance prices are still provisional.
