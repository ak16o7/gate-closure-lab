# BESS backtest (Phase 3)

Produced by `gateclosure backtest` on 2026-12-14. Every number below is read from `reports/results.json`. Chart data are in `reports/backtest/*.csv`.

- **Window:** complete delivery days 2025-10-01 to 2026-09-10 (N = 345 days). Days left out by config: none. For an incomplete day-ahead curve: none.
- **Asset:** BESS 10 MW / 20 MWh. Every day starts and ends at 50% state of charge, so days are independent. Full assumptions at the end.
- **Intervals:** 95% percentile intervals from a bootstrap that resamples whole delivery days (2000 resamples, seed 20261209). Benchmarks run on the same days, so differences are paired by day.
- **What this cannot show:** OMIE publishes trades, not orders. Every fill model is an assumption about how an order would have met the tape. None sees the order book.

## Headline

The headline strategy (B3: day-ahead schedule, then rolling re-optimisation in the continuous market with taker fills) earns **89.6k EUR/MW/yr** (95% CI 85.8k to 93.5k).
That is 23.4k (21.9k to 24.8k) more than day-ahead alone, and the interval excludes zero.
The same decision rule with naive fills (M0: the whole order at the next window's VWAP, no size limit) reports 145.2k EUR/MW/yr, 62.0% more (55.6k EUR/MW/yr): the gap between what most backtests do and the taker model.
B3 captures 103.9% of B5, the one-shot perfect-foresight schedule at realised ID3_gct prices without costs.
B3 - B5 = 3.3k EUR/MW/yr (95% CI 0.9k to 5.9k), so B5 is not an upper bound here: a strategy that re-trades through the session can sell high and buy back low within a contract, which a single trade at one index price cannot.

| Benchmark | EUR/MW/yr | 95% CI | Cycles/day | Discharged MWh/day | Daily P&L P5 | P95 | Worst day | Residual imbalance MWh/day | Execution cost EUR/MWh |
|---|---|---|---|---|---|---|---|---|---|
| B0 day-ahead only (ex post) | 66.3k | 62.9k to 69.7k | 1.58 | 29.6 | 461 | 3,355 | 199 | 0.000 | n/a |
| B1 B0 + intraday auctions (ex post) | 77.7k | 74.2k to 81.3k | 1.79 | 33.6 | 686 | 3,741 | 314 | 0.000 | n/a |
| B2 B0 + continuous, M0 naive fills | 145.2k | 139.9k to 150.3k | 1.87 | 35.2 | 1,988 | 6,341 | 1,302 | 0.014 | 1.32 |
| B3 B0 + continuous, M1 taker fills (headline) | 89.6k | 85.8k to 93.5k | 1.88 | 35.2 | 879 | 4,147 | 433 | 0.165 | 1.69 |
| B4 B0 + continuous, M2 passive fills | 70.2k | 66.8k to 73.9k | 1.88 | 35.3 | 455 | 3,449 | -198 | 1.153 | -0.83 |
| B4 B0 + continuous, M3 hybrid fills | 75.1k | 71.5k to 78.7k | 1.87 | 35.1 | 644 | 3,565 | 94 | 0.241 | 0.13 |
| B5 perfect foresight at ID3_gct, no costs | 86.3k | 82.6k to 89.8k | 1.98 | 37.2 | 818 | 3,890 | 251 | 0.000 | n/a |

## Continuous trading with taker fills adds 23.4k EUR/MW/yr over day-ahead alone. Naive fills would report 62.0% more than the taker model

![Continuous trading with taker fills adds 23.4k EUR/MW/yr over day-ahead alone. Naive fills would report 62.0% more than the taker model](figures/backtest_waterfall.png)

[Interactive version](figures/backtest_waterfall.html)

*2025-10-01 to 2026-09-10 · N = 345 delivery days · bars: EUR per MW per year. Whiskers: 95% day-block bootstrap. Hatched: not achievable*

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| B1 - B0 (auctions, ex post) | 11,481.76 | 10,818.63 to 12,194.60 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 - B0 (continuous, M1) | 23,363.79 | 21,877.67 to 24,829.83 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B4 M2 - B0 (passive) | 3,950.17 | 2,581.06 to 5,272.33 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B4 M3 - B0 (hybrid) | 8,801.90 | 7,854.96 to 9,760.09 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B2 - B3 (fill-model inflation) | 55,566.29 | 52,853.83 to 58,618.66 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| (B2 - B3) / B3 | 62.0% | 58.1% to 66.2% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 / B5 (capture ratio) | 103.9% | 101.0% to 106.9% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 - B5 | 3,339.33 | 897.70 to 5,882.26 | 345 delivery days | 2025-10-01 to 2026-09-10 |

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

## Where the continuous value comes from

B3 pays 1.69 EUR/MWh against the mark (half-spread, impact and fee). Measured against the tape that followed, as side x (reference - fill price) per MWh filled, its fills come to 0.22 EUR/MWh against the VWAP of the trades printed in the fill window and 1.38 EUR/MWh against the contract's ID1_gct. These are ex post measures, never decision inputs. The price kept moving the way B3 traded, so a fill was worth more at gate closure than it cost. Repeated over 279 MWh traded a day against 35 MWh of physical throughput, this is where B3's continuous value comes from, and why B3 can beat B5, which trades each contract once at ID3_gct. Trade data cannot split this into reversion of prices that overshot and bid-ask bounce (a mark sitting at the bid when the LP buys, so the true offer was a full spread away). With no order book, the half-spread is the assumption to stress. At 2 times the estimated half-spread, B3 - B0 is 18.1k EUR/MW/yr (95% CI 16.8k to 19.4k) against 23.4k at the estimate.

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| B3 cost against the mark, incl. fee (EUR/MWh) | 1.69 | 1.64 to 1.74 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 fill against the fill window's VWAP (EUR/MWh) | 0.22 | 0.13 to 0.31 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 fill against ID1_gct (EUR/MWh) | 1.38 | 1.24 to 1.51 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| M2 (passive) fill against ID1_gct (EUR/MWh) | -0.10 | -0.32 to 0.12 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| M3 (hybrid) fill against ID1_gct (EUR/MWh) | 0.02 | -0.17 to 0.20 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| M0 (naive) fill against ID1_gct (EUR/MWh) | 1.71 | 1.64 to 1.78 | 345 delivery days | 2025-10-01 to 2026-09-10 |

## Sensitivities

One setting at a time around the defaults. Everything else as in the assumptions table. B0 changes only with the asset settings (duration, fee, degradation).

| Parameter | Value | B3 EUR/MW/yr | 95% CI | B3 - B0 EUR/MW/yr | 95% CI |
|---|---|---|---|---|---|
| Degradation (EUR/MWh discharged) | 0 | 94.4k | 90.5k to 98.3k | 23.6k | 22.1k to 25.1k |
| Degradation (EUR/MWh discharged) | 4 (default) | 89.6k | 85.8k to 93.5k | 23.4k | 21.9k to 24.8k |
| Degradation (EUR/MWh discharged) | 8 | 84.6k | 80.7k to 88.6k | 22.5k | 21.1k to 24.0k |
| Duration (h, at 10 MW) | 1 | 51.5k | 49.3k to 53.6k | 15.6k | 14.6k to 16.7k |
| Duration (h, at 10 MW) | 2 (default) | 89.6k | 85.8k to 93.5k | 23.4k | 21.9k to 24.8k |
| Duration (h, at 10 MW) | 4 | 144.8k | 138.1k to 151.6k | 28.7k | 27.1k to 30.3k |
| Fee (EUR/MWh per side) | 0 (default) | 89.6k | 85.8k to 93.5k | 23.4k | 21.9k to 24.8k |
| Fee (EUR/MWh per side) | 0.1 | 88.6k | 84.7k to 92.4k | 22.5k | 21.1k to 24.0k |
| Fee (EUR/MWh per side) | 0.3 | 86.6k | 82.7k to 90.4k | 21.0k | 19.6k to 22.4k |
| Half-spread (x the estimate) | 1 (default) | 89.6k | 85.8k to 93.5k | 23.4k | 21.9k to 24.8k |
| Half-spread (x the estimate) | 1.5 | 86.7k | 82.9k to 90.4k | 20.4k | 19.1k to 21.8k |
| Half-spread (x the estimate) | 2 | 84.4k | 80.7k to 88.1k | 18.1k | 16.8k to 19.4k |
| Participation cap π | 0.05 | 85.7k | 81.8k to 89.5k | 19.4k | 18.3k to 20.6k |
| Participation cap π | 0.1 (default) | 89.6k | 85.8k to 93.5k | 23.4k | 21.9k to 24.8k |
| Participation cap π | 0.25 | 91.8k | 87.9k to 95.7k | 25.5k | 23.8k to 27.2k |
| Decision step Δ (min) | 5 | 90.5k | 86.7k to 94.4k | 24.2k | 22.7k to 25.8k |
| Decision step Δ (min) | 15 (default) | 89.6k | 85.8k to 93.5k | 23.4k | 21.9k to 24.8k |
| Decision step Δ (min) | 60 | 84.1k | 80.5k to 87.9k | 17.9k | 16.8k to 19.1k |

## Imbalance at its expected cost (B3_EXP)

B3_EXP is B3 with one change: its decisions price a position left open at the mark plus the expected cost of staying short (short imbalance price - ID1_gct) or minus that of staying long (ID1_gct - long imbalance price), instead of the 10,000 EUR/MWh penalty. The expected costs are means by local delivery hour over the 90 delivery days ending 2 days before the day traded (REE publishes imbalance prices after delivery), floored at 0 EUR/MWh. The battery still follows its positions as closely as it physically can, and both variants are settled at the published imbalance prices.

B3_EXP leaves 17.15 MWh/day open against 0.165 for B3, and earns less: -6.4k EUR/MW/yr (95% CI -8.1k to -4.9k, 345 delivery days, 2025-10-01 to 2026-09-10). Leaving a position open because its expected imbalance cost looks small does not pay: the penalty rule, which closes every position it can, earns more.

The difference splits in two. Imbalance prices beyond ID1_gct on the energy left open account for -0.6k EUR/MW/yr (95% CI -2.0k to 0.8k). The trading itself, with open energy valued at ID1_gct, for -5.8k (95% CI -6.8k to -4.8k). Per MWh left open, the premium came to 0.96 EUR/MWh against the 6.38 the decisions expected. Most of the loss is therefore not the imbalance price: it sits in the price moves between a decision to leave energy open and gate closure, which a premium measured against ID1_gct does not price. Energy left open stays exposed to the market until gate closure, and on these data that exposure cost more than closing would have.

| Statistic | Value | 95% CI | N |
|---|---|---|---|
| B3_EXP, EUR/MW/yr | 83.2k | 79.0k to 87.5k | 345 delivery days |
| B3_EXP - B3, EUR/MW/yr | -6.4k | -8.1k to -4.9k | 345 delivery days |
|   of which imbalance prices beyond ID1_gct, EUR/MW/yr | -0.6k | -2.0k to 0.8k | 345 delivery days |
|   of which trading, open energy valued at ID1_gct, EUR/MW/yr | -5.8k | -6.8k to -4.8k | 345 delivery days |
| B3_EXP residual imbalance, MWh/day | 17.15 | 16.18 to 18.12 | 345 delivery days |
| B3 residual imbalance, MWh/day | 0.16 | 0.13 to 0.21 | 345 delivery days |
| B3_EXP: imbalance cost beyond closing at ID1_gct, EUR/MWh (realised) | 0.96 | -1.24 to 3.29 | 345 delivery days |
| B3_EXP: the same, as its decisions expected it, EUR/MWh | 6.38 | 6.01 to 6.78 | 345 delivery days |

## Spread estimates and the fallback

55.7% of consecutive trades in a contract print at the same price, and 67.1% share a one-second timestamp: one aggressive order filling several resting orders. The SPEC fallback, the median |price change| of pairs under 60 s apart, is therefore 0.00 EUR/MWh, which would make trading free whenever the Roll estimator is undefined. The fallback used is the median over the pairs whose price changed, 0.52 EUR/MWh over the window (setting `costs.fallback_statistic` in `config/backtest/default.yaml`).
The Roll estimator itself prices 42.5% of the tradable contract-steps. The rest use the fallback by minutes to gate closure (`reports/backtest/ticks_by_bucket.csv`).

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| Consecutive trades at the same price | 55.7% | 55.3% to 56.2% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Consecutive trades in the same second | 67.1% | 66.8% to 67.5% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Median \|change\|, all pairs (EUR/MWh) | 0.00 | 0.00 to 0.00 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Median \|change\|, price-changing pairs (EUR/MWh) | 0.52 | 0.51 to 0.55 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Tradable steps priced by Roll | 42.5% | 41.9% to 43.2% | 345 delivery days | 2025-10-01 to 2026-09-10 |

## Reading the benchmarks

- **Ex post benchmarks.** B0 trades the day-ahead price as a price taker. B1 then re-optimises at the realised IDA1-3 clearing prices. Neither could be executed exactly like this: a bid sets or meets a price it does not know in advance.
- **One decision rule.** B2, B3 and both B4 variants place the same orders given the same state. Only fills differ. The rule prices trades with the taker cost (half-spread + fee), so the passive variants are not optimised for passive execution.
- **Residual imbalance.** Partial fills can leave the schedule unbalanced at gate closure. The LP keeps it near zero with a large penalty. Whatever remains is settled as in the assumptions table and reported per benchmark in the scorecard. For B3, 100.0% of the residual imbalance (0.165 MWh/day) was settled at published imbalance prices, at a cost of 11.2 EUR/day.
- **Auction prices.** 45 auction-days have no price. OMIE published no result (the file holds only `MARGINALPIBC;` and `*`) for 43: 2025-10-08 IDA1, 2025-10-15 IDA1, 2025-10-27 IDA1, 2025-11-01 IDA1, 2025-11-14 IDA1, 2025-11-25 IDA1, 2025-11-30 IDA1, 2025-12-10 IDA1, 2025-12-31 IDA1, 2026-01-14 IDA1, 2026-01-15 IDA1, 2026-01-16 IDA1, 2026-01-20 IDA1, 2026-03-20 IDA1, 2026-04-01 IDA1, 2026-04-01 IDA3, 2026-04-16 IDA1, 2026-04-16 IDA2, 2026-04-17 IDA1, 2026-04-22 IDA2, 2026-04-22 IDA3, 2026-05-07 IDA1, 2026-05-14 IDA1, 2026-05-18 IDA1, 2026-05-21 IDA1, 2026-06-17 IDA1, 2026-06-19 IDA1, 2026-06-27 IDA1, 2026-07-16 IDA1, 2026-07-24 IDA1, 2026-07-30 IDA1, 2026-08-04 IDA1, 2026-08-05 IDA1, 2026-08-07 IDA1, 2026-08-09 IDA1, 2026-08-10 IDA1, 2026-08-11 IDA1, 2026-08-14 IDA1, 2026-08-18 IDA2, 2026-08-19 IDA1, 2026-08-27 IDA2, 2026-09-01 IDA1, 2026-09-05 IDA1. The file is missing on OMIE's server (HTTP 404, every version) for 2: 2026-03-17 IDA1, 2026-08-12 IDA1. B1 skips that auction on those days.
- **Fees.** OMIE charges no fee per MWh traded: OMIE operator fee 13.31 EUR per MW of available power per month from 2025-01-01 (117 EUR/MW/yr at 73% availability), then 14.36 EUR per MW of available power per month from 2026-01-01 (126 EUR/MW/yr at 73% availability) (reports/qa.md, section 14). A fee per MWh, as a representative or clearing member might charge, is priced in the sensitivity rows.
- **Checks.** Over every benchmark and day, cash recomputed from the trade rows differs from the running total by at most 1.8e-12 EUR, and the physical schedule differs from the net position plus imbalance by at most 7.3e-12 MWh.
- **Replay.** [replay_2026-03-11.html](replay_2026-03-11.html) replays the day with the largest mean |ID3_gct - day-ahead| (46.1 EUR/MWh): three contracts with the one-minute trade tape, the mark, gate closure, halts, B3's orders and fills, and the state of charge.

## Assumptions

| Assumption | Value | Config |
|---|---|---|
| Asset | 10 MW / 20 MWh battery (2 h at full power) | `config/assets/bess_default.yaml` |
| Round-trip efficiency | 88%, split as sqrt = 93.8% each way | `config/assets/bess_default.yaml` |
| State of charge | 5% to 95%. Starts and ends each day at 50% / 50% | `config/assets/bess_default.yaml` |
| Cycles | at most 2 per day (energy drawn from the cells / capacity) | `config/assets/bess_default.yaml` |
| Degradation | 4 EUR/MWh discharged | `config/assets/bess_default.yaml` |
| Fees | OMIE operator fee 13.31 EUR per MW of available power per month from 2025-01-01 (117 EUR/MW/yr at 73% availability), then 14.36 EUR per MW of available power per month from 2026-01-01 (126 EUR/MW/yr at 73% availability). No fee per MWh traded | `config/assets/bess_default.yaml` |
| Minimum order | 0.1 MW (orders are rounded down) | `config/assets/bess_default.yaml` |
| Reference zone | ES | `config/backtest/default.yaml` (`reference_zone`) |
| Decision clock | every 15 min (UTC grid) from contract opening to the last gate closure. No orders during auction halts. A decision at t sees only trades before t | `config/backtest/default.yaml` (`replay`) |
| Mark | VWAP of the last 15 min before t, else the last trade, else day-ahead. A contract whose last trade is older than 60 min is not traded | `config/backtest/default.yaml` (`mark`) |
| Half-spread | Roll estimator on trade-to-trade price changes over the last 60 min (at least 10 pairs, negative autocovariance), otherwise the median \|price change\| of price-changing pairs under 60 s apart, by minutes to gate closure, from the 14 previous delivery days | `config/backtest/default.yaml` (`costs`) |
| Volatility sigma | std of trade-to-trade price changes over the same window (at least 10), else the same kind of fallback | `config/backtest/default.yaml` (`costs`) |
| Fill models | M1 price = mark ± (half-spread + kappa sigma sqrt(q/V)), kappa = 1. Fills at most π = 10% of the volume V in (t, t + Δ], M2 passive limit at mark ∓ half-spread, M3 switches to M1 30 min before gate closure | `config/backtest/default.yaml` (`fills`) |
| Order rule | re-solve the LP each step. Send the change only if it beats doing nothing by more than 2 EUR after costs | `config/backtest/default.yaml` (`strategy`) |
| Imbalance | LP penalty 10,000 EUR/MWh. settled residual at REE's published imbalance prices per 15 min (e·sios: a long position receives the up price, a short one pays the down price, P.O. 14.4). Where none is published, a proxy: short pays max(DA, ID1_gct) + 20, long receives min(DA, ID1_gct) - 20 EUR/MWh | `config/backtest/default.yaml` (`strategy`, `settlement`) |
| Expected-imbalance variant (B3_EXP) | B3 whose decisions price an open position at the mark ± its expected imbalance premium against the late price (id1_gct), by local delivery hour, from the 90 delivery days ending 2 days before the day traded, floored at 0 EUR/MWh. Dispatch and settlement as B3 | `config/backtest/default.yaml` (`sensitivities`) |
| Sensitivities | π 0.05 / 0.1 / 0.25. Δ 5 / 15 / 60 min. Duration 1 / 2 / 4 h. Fee 0 / 0.1 / 0.3. Degradation 0 / 4 / 8. Half-spread x 1 / 1.5 / 2 | `config/backtest/default.yaml` (`sensitivities`) |
