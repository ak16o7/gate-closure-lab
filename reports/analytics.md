# Microstructure analytics (Phase 2)

Produced by `gateclosure analytics` on 2026-12-17. Every number below is read from `reports/results.json`. Chart data are in `reports/analytics/*.csv`.

- **Window:** complete delivery days 2025-03-19 to 2026-09-10 (N = 539 days). Days left out by config: none.
- **Market:** Iberian continuous intraday (SIDC, local NEMO OMIE). Price statistics use trades with an ES leg, as OMIE's published ES prices do. Volume and flow statistics use every trade once.
- **Intervals:** 95% percentile intervals from a circular block bootstrap that resamples runs of 7 consecutive delivery days (2000 resamples, seed 20261209). Fitted models are scored out of sample only, walk-forward by month.
- **What this cannot show:** OMIE publishes trades, not orders, so nothing here describes the order book, bid-ask spreads or depth.

## A. Term structure: liquidity and price variability before gate closure

### 1. 34.2% of volume trades in the last hour before gate closure, against 0.0% in the last hour before delivery

![34.2% of volume trades in the last hour before gate closure, against 0.0% in the last hour before delivery](figures/term_structure.png)

*2025-03-19 to 2026-09-10 · N = 539 delivery days · 28,170,559 trades · 5-minute buckets · 95% block bootstrap band*

**Trading implication.** Liquidity and price risk peak together: in the last 30 minutes before gate closure the 5-minute VWAP moves with a standard deviation of 13.8 €/MWh, 2.2 times the 6.2 €/MWh seen 4-6 hours out (mean absolute change 5.3 €/MWh against 3.0 €/MWh), so leaving size to the final minutes buys volume at the cost of the session's largest moves.

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| Share of volume, last 60 min before gate closure | 34.2% | 33.4% to 34.9% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Share of volume, last 30 min before gate closure | 21.8% | 21.3% to 22.4% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Share of volume, last 15 min before gate closure | 14.1% | 13.7% to 14.5% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Share of trades, last 60 min before gate closure | 34.8% | 34.2% to 35.3% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Share of volume, last 60 min before delivery | 0.0% | 0.0% to 0.0% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Share of volume, last 120 min before delivery | 24.9% | 24.3% to 25.5% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Std of 5-min VWAP change, 0-30 min before gate closure (EUR/MWh) | 13.84 | 9.04 to 20.05 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Std of 5-min VWAP change, 240-360 min before gate closure (EUR/MWh) | 6.21 | 5.75 to 6.83 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Ratio of the two | 2.23 | 1.43 to 3.29 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Mean absolute 5-min VWAP change, 0-30 min (EUR/MWh) | 5.27 | 4.98 to 5.61 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Mean absolute 5-min VWAP change, 240-360 min (EUR/MWh) | 2.97 | 2.84 to 3.10 | 539 delivery days | 2025-03-19 to 2026-09-10 |

- Volume and trade counts use every trade with a known timestamp, each counted once. Trades with an ambiguous DST timestamp are left out.
- Price changes use trades with an ES leg: per contract, the VWAP of each 5-minute bucket minus the VWAP of the bucket before it, where both traded. Changes are in EUR/MWh (never log returns: prices go negative).
- The standard deviation near gate closure is driven by a few extreme prints (hence its wide interval). The mean absolute change is much less sensitive to them. Values above the chart's range are written at the top of the panel.

## B. Indices: gate-closure-relative, and why delivery-relative ones break

### 2. The EPEX-style ID1 has a price for 0.0% of Iberian contracts: gate closure comes 60-105 minutes before delivery

![The EPEX-style ID1 has a price for 0.0% of Iberian contracts: gate closure comes 60-105 minutes before delivery](figures/index_coverage.png)

*2025-03-19 to 2026-09-10 · N = 539 delivery days · ES contracts (trades with an ES leg)*

**Trading implication.** Benchmark and settle Iberian continuous trades against gate-closure-relative indices: ID3_gct covers 99.8% of contracts and 53.8% of volume, while a delivery-relative ID1 never prints and a delivery-relative ID3 holds only 41.8% of volume.

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| Contracts with a price for IDFull | 100.0% | 100.0% to 100.0% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Contracts with a price for ID3_gct | 99.8% | 99.6% to 99.9% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Contracts with a price for ID1_gct | 99.4% | 99.2% to 99.7% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Contracts with a price for ID3 before delivery | 99.7% | 99.4% to 99.9% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Contracts with a price for ID1 before delivery | 0.0% | 0.0% to 0.0% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Volume inside the ID3_gct window | 53.8% | 52.8% to 54.8% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Volume inside the ID1_gct window | 33.8% | 33.0% to 34.5% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Volume inside the ID3 before delivery window | 41.8% | 40.9% to 42.7% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Volume inside the ID1 before delivery window | 0.0% | 0.0% to 0.0% | 539 delivery days | 2025-03-19 to 2026-09-10 |

- ID3_gct = VWAP over [GC - 3 h, GC]. ID1_gct = VWAP over [GC - 1 h, GC]. ID3 and ID1 before delivery = VWAP over [start - 3 h, start) and [start - 1 h, start), as EPEX defines them.
- Gate closure follows the 24 hourly rounds in config/markets/es.yaml: every quarter-hour of a delivery hour closes together, before the hour starts.

### 3. ID3_gct settles a median 8.2 €/MWh away from the day-ahead price, and 21.4% of quarter-hours are more than 20 €/MWh away

![ID3_gct settles a median 8.2 €/MWh away from the day-ahead price, and 21.4% of quarter-hours are more than 20 €/MWh away](figures/spread_to_day_ahead.png)

*2025-10-01 to 2026-09-10 · N = 345 delivery days · 15-minute day-ahead regime, months before it shown in grey*

**Trading implication.** Day-ahead positions carried into the continuous market are re-priced routinely and with fat tails (1st and 99th percentiles -57.9 €/MWh and 49.7 €/MWh), and the continuous market has cleared below day-ahead on average (-1.9 €/MWh).

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| Median abs(ID3_gct - DA), EUR/MWh | 8.22 | 7.61 to 8.83 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Mean ID3_gct - DA, EUR/MWh | -1.89 | -3.04 to -0.83 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Share with abs(ID3_gct - DA) > 20 EUR/MWh | 21.4% | 19.4% to 23.4% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| 1st percentile, EUR/MWh | -57.92 | -63.76 to -52.49 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| 5th percentile, EUR/MWh | -33.63 | -36.74 to -31.13 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| 95th percentile, EUR/MWh | 27.37 | 24.58 to 29.91 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| 99th percentile, EUR/MWh | 49.65 | 44.21 to 56.30 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Median abs spread, hourly day-ahead regime, EUR/MWh | 9.96 | 9.34 to 10.54 | 194 delivery days | 2025-03-19 to 2025-09-30 |
| Share > 20 EUR/MWh, hourly day-ahead regime | 26.6% | 24.6% to 28.6% | 194 delivery days | 2025-03-19 to 2025-09-30 |

- Headline spreads use the 15-minute day-ahead regime (from 2025-10-01), where both prices are quarter-hourly. Before it, each quarter-hour is compared with its hour's day-ahead price, which adds the intra-hour shape to the spread. Those months are reported separately.
- Quantile intervals resample whole delivery days and recompute the pooled quantile over all their contracts.

## C. Efficiency: does the price path predict the late price?

### 4. Price history barely predicts the late price: out-of-sample R² is at most 2.4% at any decision time

![Price history barely predicts the late price: out-of-sample R² is at most 2.4% at any decision time](figures/efficiency.png)

*2025-05-01 to 2026-09-10 · N = 498 delivery days · walk-forward by month, out of sample only*

**Trading implication.** The price path on its own is a poor forecaster: the model calls the direction of the late move right 53.7% to 54.5% of the time (better than a constant-drift forecast at 360 min, 180 min, 120 min, 60 min, 30 min before gate closure) but does not reduce the forecast error. A weak signal can still pay when it is traded often and cheaply (the backtest's fills are measured against ID1_gct in reports/backtest.md), but a desk should look to fundamentals, flow information and execution before charting the continuous price.

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| Out-of-sample R², GC - 360 min | 2.4% | -1.5% to 6.8% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate, GC - 360 min | 54.5% | 53.3% to 55.7% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate of the constant-drift benchmark, GC - 360 min | 49.3% | 47.6% to 51.0% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| 1 - MAE / MAE(zero), GC - 360 min | 0.3% | -0.8% to 1.4% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Out-of-sample R², GC - 180 min | 1.0% | -0.2% to 2.2% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate, GC - 180 min | 54.0% | 53.2% to 54.8% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate of the constant-drift benchmark, GC - 180 min | 49.1% | 47.5% to 50.6% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| 1 - MAE / MAE(zero), GC - 180 min | 0.0% | -0.6% to 0.6% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Out-of-sample R², GC - 120 min | 1.2% | -0.2% to 2.6% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate, GC - 120 min | 54.2% | 53.5% to 55.0% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate of the constant-drift benchmark, GC - 120 min | 50.9% | 49.5% to 52.2% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| 1 - MAE / MAE(zero), GC - 120 min | 0.3% | -0.4% to 0.9% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Out-of-sample R², GC - 60 min | 0.7% | -2.9% to 3.3% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate, GC - 60 min | 53.7% | 52.9% to 54.4% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate of the constant-drift benchmark, GC - 60 min | 50.2% | 49.0% to 51.3% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| 1 - MAE / MAE(zero), GC - 60 min | -0.3% | -0.9% to 0.4% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Out-of-sample R², GC - 30 min | 1.1% | -0.2% to 2.3% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate, GC - 30 min | 54.2% | 53.4% to 55.0% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate of the constant-drift benchmark, GC - 30 min | 51.9% | 50.8% to 53.0% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| 1 - MAE / MAE(zero), GC - 30 min | -1.1% | -1.7% to -0.4% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Out-of-sample R², GC - 15 min | 1.3% | -0.6% to 3.0% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate, GC - 15 min | 53.7% | 52.8% to 54.6% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| Hit rate of the constant-drift benchmark, GC - 15 min | 53.9% | 52.6% to 55.2% | 498 delivery days | 2025-05-01 to 2026-09-10 |
| 1 - MAE / MAE(zero), GC - 15 min | -1.8% | -2.6% to -1.1% | 498 delivery days | 2025-05-01 to 2026-09-10 |

- Decision time t = GC - tau. Features use only trades before t: VWAP over the last 15 min (VWAP_tau, contracts without such trades drop out), its drift against the 45 min before, the day-ahead price minus VWAP_tau, log volume traded so far, the delivery hour and whether a scheduled auction halt lies between t and gate closure.
- Target: ID1_gct - VWAP_tau. When tau is under an hour, part of the ID1 window is already known at t, so the target uses only the part at or after t. A zero forecast is then the martingale benchmark at every tau.
- Ordinary least squares, refitted for each month on all earlier months (first test month after 2 training months). R² = 1 - SSE(model) / SSE(zero forecast). The constant-drift benchmark forecasts the training mean. No R² interval excludes zero.
- A no-look-ahead test (tests/test_analytics.py) checks that the features are unchanged when every trade at or after t is deleted.

## D. Auctions: the continuous market around the IDA halts

### 5. Cross-border trading stops in the 20 minutes before each auction, and volume falls to 11% (IDA2) and 8% (IDA3) of its level an hour earlier

![Cross-border trading stops in the 20 minutes before each auction, and volume falls to 11% (IDA2) and 8% (IDA3) of its level an hour earlier](figures/auction_halts.png)

*2025-03-19 to 2026-09-10 · N = 532 delivery days · covered contracts of each halt, trades with an ES leg*

**Trading implication.** Do not plan execution in the 20 minutes before IDA gate closure: foreign counterparties are gone (IDA2 cross-border share 0.0% against 56.6% an hour earlier, IDA3 cross-border share 0.0% against 68.4% an hour earlier), and volume comes back at the reopening (IDA2 436 MWh in the first 20 min, IDA3 433 MWh in the first 20 min).

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| IDA2: volume in the 20 min before the halt, MWh | 8.33 | 6.07 to 10.86 | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: same window an hour earlier, MWh | 76.28 | 61.82 to 95.46 | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: ratio of the two | 10.9% | 7.3% to 15.6% | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: volume in the 20 min after the halt, MWh | 436.49 | 391.24 to 485.70 | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: cross-border share before the halt | 0.0% | 0.0% to 0.0% | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: cross-border share an hour earlier | 56.6% | 47.1% to 66.0% | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: cross-border share after the halt | 42.1% | 37.4% to 46.7% | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: volume in the 20 min before the halt, MWh | 8.53 | 6.88 to 10.32 | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: same window an hour earlier, MWh | 111.46 | 96.61 to 128.72 | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: ratio of the two | 7.7% | 6.0% to 9.8% | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: volume in the 20 min after the halt, MWh | 432.96 | 397.40 to 469.55 | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: cross-border share before the halt | 0.0% | 0.0% to 0.0% | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: cross-border share an hour earlier | 68.4% | 61.8% to 74.0% | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: cross-border share after the halt | 55.8% | 51.1% to 60.2% | 537 delivery days | 2025-03-19 to 2026-09-10 |

- Timing (NEMO Committee, Information Package About Intraday Auction - IDA, p. 4): SIDC halts cross-border allocation in continuous trading from 20 minutes before each IDA gate closure for 40 minutes. Final results are published, and cross-border continuous trading reopens, 20 minutes after gate closure. OMIE's files show no trade at all in those last 20 minutes (the halt in config/markets/es.yaml).
- The cross-border share falls to exactly zero while SIDC has suspended cross-border allocation, as it must if a blank side is a counterparty outside MIBEL (reports/qa.md, section 17, checks that reading against OMIE's published volumes).
- Covered contracts: those with a clearing price for the auction. A cancelled auction publishes none and is left out. The placebo moves both windows 60 min earlier.

### 6. After the halt the continuous price moves to the auction price: slope 0.80 (IDA2) and 0.89 (IDA3)

![After the halt the continuous price moves to the auction price: slope 0.80 (IDA2) and 0.89 (IDA3)](figures/auction_convergence.png)

*2025-03-19 to 2026-09-10 · N = 532 delivery days · contracts traded in the 10 min before and after the halt. Binned means*

**Trading implication.** Mark continuous positions to the auction price at the reopening: the clearing price, public when trading resumes, explains 69% (IDA2) and 83% (IDA3) of the jump out of sample, but the pre-halt price can no longer be traded by then, so this is a valuation rule rather than a free trade.

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| IDA2: std of the jump across the halt, EUR/MWh | 23.17 | 17.53 to 27.92 | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: std of the placebo jump, EUR/MWh | 5.75 | 5.11 to 6.36 | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: ratio of the two | 4.03 | 2.93 to 5.10 | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: mean abs(IDA - VWAP before), EUR/MWh | 17.88 | 14.36 to 22.30 | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: mean abs(IDA - VWAP after), EUR/MWh | 8.58 | 7.41 to 10.02 | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: slope of the jump on (IDA - VWAP before) | 0.80 | 0.67 to 0.88 | 532 delivery days | 2025-03-19 to 2026-09-10 |
| IDA2: out-of-sample R² of that forecast | 68.9% | 60.7% to 78.1% | 165 delivery days | 2025-05-14 to 2026-09-07 |
| IDA2: its hit rate | 76.9% | 69.5% to 83.7% | 165 delivery days | 2025-05-14 to 2026-09-07 |
| IDA3: std of the jump across the halt, EUR/MWh | 26.35 | 14.99 to 39.34 | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: std of the placebo jump, EUR/MWh | 6.75 | 5.79 to 7.77 | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: ratio of the two | 3.91 | 2.13 to 6.08 | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: mean abs(IDA - VWAP before), EUR/MWh | 15.27 | 11.36 to 20.95 | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: mean abs(IDA - VWAP after), EUR/MWh | 6.64 | 5.83 to 7.55 | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: slope of the jump on (IDA - VWAP before) | 0.89 | 0.75 to 0.94 | 537 delivery days | 2025-03-19 to 2026-09-10 |
| IDA3: out-of-sample R² of that forecast | 82.8% | 68.2% to 86.3% | 224 delivery days | 2025-05-02 to 2026-09-10 |
| IDA3: its hit rate | 82.1% | 77.4% to 86.3% | 224 delivery days | 2025-05-02 to 2026-09-10 |

- Jump = VWAP in the 10 min after the halt minus VWAP in the 10 min before it, per covered contract that traded in both windows. Few contracts trade right before the halt, so N is small (see the notes in results.json).
- The slope is descriptive (all data). The forecast is scored out of sample, walk-forward by month.

## E. Coupling: cross-border share and direction

### 7. 35% of contracts trade almost only inside Iberia and 44% mostly abroad, and the cross-border flow reverses over the day

![35% of contracts trade almost only inside Iberia and 44% mostly abroad, and the cross-border flow reverses over the day](figures/coupling.png)

*2025-03-19 to 2026-09-10 · N = 539 delivery days · blank side = counterparty outside MIBEL (reports/qa.md, section 17)*

**Trading implication.** Continuous cross-border flow is balanced in night hours (00-06 h, 12 MWh per hour, interval spans zero), a net import in midday hours (11-16 h, 51 MWh per hour) and a net export in evening hours (20-23 h, 108 MWh per hour). This fits leftover cross-border capacity running against the day-ahead flow, so a desk should expect foreign liquidity only in the direction the day-ahead left open. Flows are not checked against ENTSO-E data.

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| Contracts with cross-border share below 0.05 (isolated) | 35.3% | 31.5% to 39.3% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Contracts in between (mixed) | 20.7% | 19.4% to 22.0% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Contracts with cross-border share 0.5 or more (coupled) | 44.0% | 40.4% to 47.4% | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Net import, night hours 00-06, MWh per delivery hour | -11.85 | -24.25 to 0.64 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Net import, midday hours 11-16, MWh per delivery hour | 50.55 | 18.04 to 82.68 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Net import, evening hours 20-23, MWh per delivery hour | -107.95 | -134.73 to -79.29 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Isolated: median abs(ID3_gct - DA), EUR/MWh | 7.31 | 6.18 to 8.41 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Isolated: std of 5-min VWAP change in the last 3 h, EUR/MWh | 8.87 | 8.15 to 9.77 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Mixed: median abs(ID3_gct - DA), EUR/MWh | 9.17 | 8.32 to 9.93 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Mixed: std of 5-min VWAP change in the last 3 h, EUR/MWh | 8.47 | 7.93 to 9.05 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| Coupled: median abs(ID3_gct - DA), EUR/MWh | 8.60 | 7.92 to 9.38 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Coupled: std of 5-min VWAP change in the last 3 h, EUR/MWh | 9.86 | 5.98 to 14.75 | 539 delivery days | 2025-03-19 to 2026-09-10 |

- A trade with one blank side is cross-border: OMIE does not name a counterparty outside MIBEL. Direction is seen from Iberia: a blank buyer is an export, a blank seller an import. The reading reproduces OMIE's published export, import and internal volumes (reports/qa.md, section 17).
- The regime of a contract uses its whole session, so it describes the market after the fact and is not a trading signal. Price behaviour by regime is in the table below.

## F. Concentration of agent volume

### 8. Volume is least concentrated in the last 15 minutes before gate closure (HHI 726) and most concentrated more than 8 hours out (HHI 1,410)

![Volume is least concentrated in the last 15 minutes before gate closure (HHI 726) and most concentrated more than 8 hours out (HHI 1,410)](figures/concentration.png)

*2025-03-19 to 2026-09-10 · N = 539 delivery days · Iberian legs only, aggregate index, no agent named*

**Trading implication.** Early prints come from a narrower set of agents, so they say more about those agents' positions than about the market's view. Near gate closure volume is spread widely enough that no single agent sets the price.

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| HHI, 0-15 min before gate closure | 726.39 | 706.95 to 747.72 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| HHI, 15-30 min before gate closure | 848.95 | 805.96 to 896.50 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| HHI, 30-60 min before gate closure | 840.19 | 804.80 to 879.20 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| HHI, 60-120 min before gate closure | 837.18 | 796.56 to 880.65 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| HHI, 120-240 min before gate closure | 964.09 | 912.65 to 1,020.41 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| HHI, 240-480 min before gate closure | 1,117.87 | 1,046.57 to 1,193.30 | 539 delivery days | 2025-03-19 to 2026-09-10 |
| HHI, 480+ min before gate closure | 1,410.08 | 1,317.82 to 1,504.57 | 539 delivery days | 2025-03-19 to 2026-09-10 |

- Each Iberian leg credits its energy to its agent. The foreign leg of a cross-border trade has no agent and is left out. HHI = 10,000 x the sum of squared agent shares, per delivery day and bucket, then averaged over days.

## G. Fundamentals: does forecast news explain the late price?

### 9. Each GW of residual load above the day-ahead forecast lifts the late price by 2.0 €/MWh, but forecast news explains only 3.3% of its spread to day-ahead

![Each GW of residual load above the day-ahead forecast lifts the late price by 2.0 €/MWh, but forecast news explains only 3.3% of its spread to day-ahead](figures/fundamentals.png)

*2025-10-01 to 2026-09-10 · N = 345 delivery days · REE forecasts H+3 - D+1, peninsular Spain*

**Trading implication.** Forecast news moves the late price in the expected direction (the slope's interval excludes zero), yet most of the spread to day-ahead is something else: a desk that tracks REE's revisions knows which way to lean, not how far the price will go.

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| Slope on residual-load revision, €/MWh per GW | 1.97 | 1.41 to 2.60 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Slope on wind revision alone, €/MWh per GW | -5.20 | -6.66 to -3.82 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Slope on solar PV revision alone, €/MWh per GW | -1.42 | -2.15 to -0.75 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Slope on demand revision alone, €/MWh per GW | 2.46 | 0.61 to 4.17 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Out-of-sample R² vs zero forecast (demand, wind, solar) | 3.3% | 1.2% to 5.3% | 284 delivery days | 2025-12-01 to 2026-09-10 |
| Out-of-sample R² vs training mean (demand, wind, solar) | 2.9% | 1.4% to 4.4% | 284 delivery days | 2025-12-01 to 2026-09-10 |
| Out-of-sample R² vs zero forecast (residual load only) | 2.5% | 0.3% to 4.5% | 284 delivery days | 2025-12-01 to 2026-09-10 |
| Mean ID3_gct - DA, €/MWh | -1.89 | -3.04 to -0.83 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Mean \|residual-load revision\|, GW | 0.97 | 0.87 to 1.07 | 345 delivery days | 2025-10-01 to 2026-09-10 |

- REE's forecasts for peninsular Spain (e·sios 1775 to 1780): D+1 is published before 11:00 the day before, one hour before the day-ahead auction closes. H+3 is made three hours before each hour. Revision = H+3 - D+1 of the contract's delivery hour, in GW. Residual load = demand - wind - solar PV.
- Timing: an hour's H+3 forecast is made while the ID3 window (the three hours before gate closure) is open, so the revisions explain the late price. They are not a signal available when the window opens.
- Slopes: OLS of ID3_gct - DA on one revision at a time over the whole window. R²: OLS on demand, wind and solar revisions, refitted for each month on all earlier months (first test month after 2 training months), scored against a zero forecast (ID3_gct = DA) and against the training mean.
- Bins in the chart group contracts by residual-load revision. Each point is the bin's mean revision and mean ID3_gct - DA, with a block bootstrap interval.

## H. The outside option: imbalance settlement against closing late

### 10. Staying open into imbalance settlement cost 14.3 €/MWh short and 17.5 €/MWh long against closing at ID1_gct, yet it was the cheaper choice in 33% and 29% of quarter-hours

![Staying open into imbalance settlement cost 14.3 €/MWh short and 17.5 €/MWh long against closing at ID1_gct, yet it was the cheaper choice in 33% and 29% of quarter-hours](figures/outside_option.png)

*2025-10-01 to 2026-09-10 · N = 345 delivery days · quarter-hours with ID1_gct and REE imbalance prices*

**Trading implication.** Close the position before gate closure: on average the imbalance price is worse than the late continuous price in both directions, most for a short position at 16:00 (28.1 €/MWh) and for a long one at 19:00 (28.1 €/MWh). The tail, not the mean, is the risk of being caught open.

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| Mean short imbalance price - ID1_gct, €/MWh | 14.33 | 12.07 to 16.63 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Median of the same, €/MWh | 10.23 | 8.39 to 12.03 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| 95th percentile, €/MWh | 79.11 | 73.46 to 84.22 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| 5th percentile, €/MWh | -41.70 | -46.53 to -37.32 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Share of quarter-hours where staying short was cheaper | 32.9% | 30.2% to 35.6% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Mean ID1_gct - long imbalance price, €/MWh | 17.54 | 15.26 to 19.91 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Median of the same, €/MWh | 13.37 | 10.57 to 16.38 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| 95th percentile, €/MWh | 79.17 | 73.56 to 84.44 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| 5th percentile, €/MWh | -39.42 | -43.37 to -35.98 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Share of quarter-hours where staying long paid more | 29.1% | 27.0% to 31.1% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Mean short price - long price, €/MWh | 31.86 | 30.07 to 33.81 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Share of quarter-hours with one single price | 26.2% | 25.1% to 27.2% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Share of priced quarter-hours with ID1_gct | 99.6% | 99.3% to 99.8% | 345 delivery days | 2025-10-01 to 2026-09-10 |

- A position still open at gate closure is settled at REE's imbalance price for its 15-minute settlement period (e·sios 686 for a long position, 687 for a short one, QA report, section 18). Closing it instead in the last hour before gate closure is priced at ID1_gct, the VWAP of that hour.
- Staying short costs short price - ID1_gct per MWh. Staying long costs ID1_gct - long price. The two add up to the gap between the short and the long price, zero when a single price applies. Quarter-hour contracts only, one per settlement period.
- Both are ex post: at gate closure the imbalance price is not yet known. Closing late also pays the half-spread and any fee, left out here. The backtest's execution cost is in reports/backtest.md.

## Settings

From `config/analytics.yaml`:

| Setting | Value |
|---|---|
| Reference zone for prices | ES |
| 15-minute day-ahead from | 2025-10-01 |
| Term-structure bucket (min) | 5 |
| ID3 / ID1 windows (min) | 180 / 60 |
| Spread threshold (EUR/MWh) | 20 |
| Decision times (min before GC) | 360, 180, 120, 60, 30, 15 |
| VWAP_tau / drift windows (min) | 15 / 45 |
| Training months before the first test month | 2 |
| Halts studied | IDA2, IDA3 |
| Liquidity / jump / placebo windows (min) | 20 / 10 / 60 |
| Coupling regimes (cross-border share) | isolated < 0.05 <= mixed < 0.5 <= coupled |
| HHI buckets (min before GC) | 0, 15, 30, 60, 120, 240, 480+ |
