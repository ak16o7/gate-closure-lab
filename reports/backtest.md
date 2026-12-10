# BESS backtest (Phase 3)

Produced by `gateclosure backtest` on 2026-12-10. Every number below is read from `reports/results.json`; chart data are in `reports/backtest/*.csv`.

- **Window:** complete delivery days 2025-10-01 to 2026-09-10 (N = 345 days). Days left out by config: none; for an incomplete day-ahead curve: none.
- **Asset:** BESS 10 MW / 20 MWh; every day starts and ends at 50% state of charge, so days are independent. Full assumptions at the end.
- **Intervals:** 95% percentile intervals from a bootstrap that resamples whole delivery days (2000 resamples, seed 20261209). Benchmarks run on the same days, so differences are paired by day.
- **What this cannot show:** OMIE publishes trades, not orders. Every fill model is an assumption about how an order would have met the tape; none sees the order book.

## Headline

The headline strategy (B3: day-ahead schedule, then rolling re-optimisation in the continuous market with taker fills) earns **89.5k EUR/MW/yr** (95% CI 85.7k to 93.4k).
That is 23.2k (21.8k to 24.7k) more than day-ahead alone, and the interval excludes zero.
The same decision rule with naive fills (M0: the whole order at the next window's VWAP, no size limit) reports 145.2k EUR/MW/yr, 62.2% more (55.7k EUR/MW/yr): the gap between what most backtests do and the taker model.
B3 captures 103.7% of B5, the one-shot perfect-foresight schedule at realised ID3_gct prices without costs.
B3 - B5 = 3.2k EUR/MW/yr (95% CI 0.8k to 5.8k), so B5 is not an upper bound here: a strategy that re-trades through the session can sell high and buy back low within a contract, which a single trade at one index price cannot.

| Benchmark | EUR/MW/yr | 95% CI | Cycles/day | Discharged MWh/day | Daily P&L P5 | P95 | Worst day | Residual imbalance MWh/day | Execution cost EUR/MWh |
|---|---|---|---|---|---|---|---|---|---|
| B0 day-ahead only (ex post) | 66.3k | 62.9k to 69.7k | 1.58 | 29.6 | 461 | 3,355 | 199 | 0.000 | n/a |
| B1 B0 + intraday auctions (ex post) | 77.7k | 74.2k to 81.3k | 1.79 | 33.6 | 686 | 3,741 | 314 | 0.000 | n/a |
| B2 B0 + continuous, M0 naive fills | 145.2k | 139.9k to 150.3k | 1.87 | 35.2 | 1,988 | 6,340 | 1,300 | 0.014 | 1.32 |
| B3 B0 + continuous, M1 taker fills (headline) | 89.5k | 85.7k to 93.4k | 1.88 | 35.2 | 877 | 4,146 | 432 | 0.165 | 1.69 |
| B4 B0 + continuous, M2 passive fills | 69.5k | 66.0k to 73.1k | 1.88 | 35.3 | 498 | 3,448 | -208 | 1.153 | -0.83 |
| B4 B0 + continuous, M3 hybrid fills | 74.9k | 71.3k to 78.5k | 1.87 | 35.1 | 624 | 3,557 | 93 | 0.241 | 0.13 |
| B5 perfect foresight at ID3_gct, no costs | 86.3k | 82.6k to 89.8k | 1.98 | 37.2 | 818 | 3,890 | 251 | 0.000 | n/a |

## Continuous trading with taker fills adds 23.2k EUR/MW/yr over day-ahead alone; naive fills would report 62.2% more than the taker model

![Continuous trading with taker fills adds 23.2k EUR/MW/yr over day-ahead alone; naive fills would report 62.2% more than the taker model](figures/backtest_waterfall.png)

[Interactive version](figures/backtest_waterfall.html)

*2025-10-01 to 2026-09-10 · N = 345 delivery days · bars: EUR per MW per year; whiskers: 95% day-block bootstrap; hatched: not achievable*

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| B1 - B0 (auctions, ex post) | 11,481.76 | 10,818.63 to 12,194.60 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 - B0 (continuous, M1) | 23,235.96 | 21,757.04 to 24,692.95 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B4 M2 - B0 (passive) | 3,213.10 | 1,858.73 to 4,504.34 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B4 M3 - B0 (hybrid) | 8,595.68 | 7,660.51 to 9,543.90 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B2 - B3 (fill-model inflation) | 55,683.14 | 52,964.80 to 58,732.70 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| (B2 - B3) / B3 | 62.2% | 58.3% to 66.5% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 / B5 (capture ratio) | 103.7% | 100.9% to 106.8% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 - B5 | 3,211.50 | 771.99 to 5,750.17 | 345 delivery days | 2025-10-01 to 2026-09-10 |

## Continuous trading beats day-ahead alone in every month

![Continuous trading beats day-ahead alone in every month](figures/backtest_monthly.png)

[Interactive version](figures/backtest_monthly.html)

*2025-10-01 to 2026-09-10 · N = 345 delivery days · each month annualised: P&L / MW / days x 365*


## 19.4% of taker fills come in the last hour before gate closure, 28.9% of passive fills

![19.4% of taker fills come in the last hour before gate closure, 28.9% of passive fills](figures/backtest_fills.png)

[Interactive version](figures/backtest_fills.html)

*2025-10-01 to 2026-09-10 · N = 345 delivery days · positive cost: worse than the mark*

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| B3 filled / ordered energy | 13.3% | 13.0% to 13.6% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| M2 filled / ordered energy | 4.6% | 4.5% to 4.8% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| M3 filled / ordered energy | 5.6% | 5.4% to 5.7% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 energy traded after day-ahead (MWh/day) | 279.48 | 271.94 to 286.90 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B2 energy traded after day-ahead (MWh/day) | 1,104.43 | 1,074.74 to 1,134.12 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 execution cost incl. fee (EUR/MWh) | 1.69 | 1.64 to 1.74 | 345 delivery days | 2025-10-01 to 2026-09-10 |

## Sensitivities

One setting at a time around the defaults; everything else as in the assumptions table. B0 changes only with the asset settings (duration, fee, degradation).

| Parameter | Value | B3 EUR/MW/yr | 95% CI | B3 - B0 EUR/MW/yr | 95% CI |
|---|---|---|---|---|---|
| Degradation (EUR/MWh discharged) | 0 | 94.2k | 90.3k to 98.1k | 23.4k | 21.9k to 24.9k |
| Degradation (EUR/MWh discharged) | 4 (default) | 89.5k | 85.7k to 93.4k | 23.2k | 21.8k to 24.7k |
| Degradation (EUR/MWh discharged) | 8 | 84.5k | 80.6k to 88.4k | 22.4k | 20.9k to 23.9k |
| Duration (h, at 10 MW) | 1 | 51.3k | 49.2k to 53.5k | 15.5k | 14.5k to 16.5k |
| Duration (h, at 10 MW) | 2 (default) | 89.5k | 85.7k to 93.4k | 23.2k | 21.8k to 24.7k |
| Duration (h, at 10 MW) | 4 | 144.7k | 138.0k to 151.5k | 28.6k | 27.0k to 30.2k |
| Fee (EUR/MWh per side) | 0 (default) | 89.5k | 85.7k to 93.4k | 23.2k | 21.8k to 24.7k |
| Fee (EUR/MWh per side) | 0.1 | 88.4k | 84.6k to 92.3k | 22.4k | 20.9k to 23.9k |
| Fee (EUR/MWh per side) | 0.3 | 86.4k | 82.6k to 90.3k | 20.9k | 19.4k to 22.3k |
| Participation cap π | 0.05 | 85.4k | 81.6k to 89.3k | 19.2k | 18.0k to 20.4k |
| Participation cap π | 0.1 (default) | 89.5k | 85.7k to 93.4k | 23.2k | 21.8k to 24.7k |
| Participation cap π | 0.25 | 91.7k | 87.8k to 95.6k | 25.5k | 23.7k to 27.1k |
| Decision step Δ (min) | 5 | 90.3k | 86.5k to 94.2k | 24.1k | 22.6k to 25.6k |
| Decision step Δ (min) | 15 (default) | 89.5k | 85.7k to 93.4k | 23.2k | 21.8k to 24.7k |
| Decision step Δ (min) | 60 | 84.1k | 80.4k to 87.8k | 17.8k | 16.7k to 19.0k |

## Spread estimates and the fallback

55.7% of consecutive trades in a contract print at the same price, and 67.1% share a one-second timestamp: one aggressive order filling several resting orders. The SPEC fallback, the median |price change| of pairs under 60 s apart, is therefore 0.00 EUR/MWh, which would make trading free whenever the Roll estimator is undefined. The fallback used is the median over the pairs whose price changed, 0.52 EUR/MWh over the window (setting `costs.fallback_statistic` in `config/backtest/default.yaml`).
The Roll estimator itself prices 42.5% of the tradable contract-steps; the rest use the fallback by minutes to gate closure (`reports/backtest/ticks_by_bucket.csv`).

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| Consecutive trades at the same price | 55.7% | 55.3% to 56.2% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Consecutive trades in the same second | 67.1% | 66.8% to 67.5% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Median \|change\|, all pairs (EUR/MWh) | 0.00 | 0.00 to 0.00 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Median \|change\|, price-changing pairs (EUR/MWh) | 0.52 | 0.51 to 0.55 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Tradable steps priced by Roll | 42.5% | 41.9% to 43.2% | 345 delivery days | 2025-10-01 to 2026-09-10 |

## Reading the benchmarks

- **Ex post benchmarks.** B0 trades the day-ahead price as a price taker; B1 then re-optimises at the realised IDA1-3 clearing prices. Neither could be executed exactly like this: a bid sets or meets a price it does not know in advance.
- **One decision rule.** B2, B3 and both B4 variants place the same orders given the same state; only fills differ. The rule prices trades with the taker cost (half-spread + fee), so the passive variants are not optimised for passive execution.
- **Residual imbalance.** Partial fills can leave the schedule unbalanced at gate closure. The LP keeps it near zero with a large penalty; whatever remains is settled at the proxy above, and reported per benchmark in the scorecard.
- **Auction prices.** 45 auction-days have no price; OMIE published no result (the file holds only `MARGINALPIBC;` and `*`) for 43: 2025-10-08 IDA1, 2025-10-15 IDA1, 2025-10-27 IDA1, 2025-11-01 IDA1, 2025-11-14 IDA1, 2025-11-25 IDA1, 2025-11-30 IDA1, 2025-12-10 IDA1, 2025-12-31 IDA1, 2026-01-14 IDA1, 2026-01-15 IDA1, 2026-01-16 IDA1, 2026-01-20 IDA1, 2026-03-20 IDA1, 2026-04-01 IDA1, 2026-04-01 IDA3, 2026-04-16 IDA1, 2026-04-16 IDA2, 2026-04-17 IDA1, 2026-04-22 IDA2, 2026-04-22 IDA3, 2026-05-07 IDA1, 2026-05-14 IDA1, 2026-05-18 IDA1, 2026-05-21 IDA1, 2026-06-17 IDA1, 2026-06-19 IDA1, 2026-06-27 IDA1, 2026-07-16 IDA1, 2026-07-24 IDA1, 2026-07-30 IDA1, 2026-08-04 IDA1, 2026-08-05 IDA1, 2026-08-07 IDA1, 2026-08-09 IDA1, 2026-08-10 IDA1, 2026-08-11 IDA1, 2026-08-14 IDA1, 2026-08-18 IDA2, 2026-08-19 IDA1, 2026-08-27 IDA2, 2026-09-01 IDA1, 2026-09-05 IDA1; the file is missing on OMIE's server (HTTP 404, every version) for 2: 2026-03-17 IDA1, 2026-08-12 IDA1. B1 skips that auction on those days.
- **Fees.** OMIE charges no fee per MWh traded: OMIE operator fee 13.31 EUR per MW of available power per month from 2025-01-01 (117 EUR/MW/yr at 73% availability); 14.36 EUR per MW of available power per month from 2026-01-01 (126 EUR/MW/yr at 73% availability) (reports/qa.md, section 14). A fee per MWh, as a representative or clearing member might charge, is priced in the sensitivity rows.
- **Checks.** Over every benchmark and day, cash recomputed from the trade rows differs from the running total by at most 1.8e-12 EUR, and the physical schedule differs from the net position plus imbalance by at most 7.3e-12 MWh.
- **Replay.** [replay_2026-03-11.html](replay_2026-03-11.html) replays the day with the largest mean |ID3_gct - day-ahead| (46.1 EUR/MWh): three contracts with the one-minute trade tape, the mark, gate closure, halts, B3's orders and fills, and the state of charge.

## Assumptions

| Assumption | Value | Config |
|---|---|---|
| Asset | 10 MW / 20 MWh battery (2 h at full power) | `config/assets/bess_default.yaml` |
| Round-trip efficiency | 88%, split as sqrt = 93.8% each way | `config/assets/bess_default.yaml` |
| State of charge | 5% to 95%; starts and ends each day at 50% / 50% | `config/assets/bess_default.yaml` |
| Cycles | at most 2 per day (energy drawn from the cells / capacity) | `config/assets/bess_default.yaml` |
| Degradation | 4 EUR/MWh discharged | `config/assets/bess_default.yaml` |
| Fees | OMIE operator fee 13.31 EUR per MW of available power per month from 2025-01-01 (117 EUR/MW/yr at 73% availability); 14.36 EUR per MW of available power per month from 2026-01-01 (126 EUR/MW/yr at 73% availability); no fee per MWh traded | `config/assets/bess_default.yaml` |
| Minimum order | 0.1 MW (orders are rounded down) | `config/assets/bess_default.yaml` |
| Reference zone | ES | `config/backtest/default.yaml` (`reference_zone`) |
| Decision clock | every 15 min (UTC grid) from contract opening to the last gate closure; no orders during auction halts; a decision at t sees only trades before t | `config/backtest/default.yaml` (`replay`) |
| Mark | VWAP of the last 15 min before t, else the last trade, else day-ahead; a contract whose last trade is older than 60 min is not traded | `config/backtest/default.yaml` (`mark`) |
| Half-spread | Roll estimator on trade-to-trade price changes over the last 60 min (at least 10 pairs, negative autocovariance); else the median \|price change\| of price-changing pairs under 60 s apart, by minutes to gate closure, from the 14 previous delivery days | `config/backtest/default.yaml` (`costs`) |
| Volatility sigma | std of trade-to-trade price changes over the same window (at least 10), else the same kind of fallback | `config/backtest/default.yaml` (`costs`) |
| Fill models | M1 price = mark ± (half-spread + kappa sigma sqrt(q/V)), kappa = 1; fills at most π = 10% of the volume V in (t, t + Δ]; M2 passive limit at mark ∓ half-spread; M3 switches to M1 30 min before gate closure | `config/backtest/default.yaml` (`fills`) |
| Order rule | re-solve the LP each step; send the change only if it beats doing nothing by more than 2 EUR after costs | `config/backtest/default.yaml` (`strategy`) |
| Imbalance | LP penalty 10,000 EUR/MWh; settled residual: short pays max(DA, ID1_gct) + 20, long receives min(DA, ID1_gct) - 20 EUR/MWh (proxy, no ESIOS token) | `config/backtest/default.yaml` (`strategy`, `settlement`) |
| Sensitivities | π 0.05 / 0.1 / 0.25; Δ 5 / 15 / 60 min; duration 1 / 2 / 4 h; fee 0 / 0.1 / 0.3; degradation 0 / 4 / 8 | `config/backtest/default.yaml` (`sensitivities`) |
