# BESS backtest (Phase 3)

Produced by `gateclosure backtest` on 2026-12-17. Every number below is read from `reports/results.json`. Chart data are in `reports/backtest/*.csv`.

- **Window:** complete delivery days 2025-10-01 to 2026-09-10 (N = 345 days). Days left out by config: none. For an incomplete day-ahead curve: none.
- **Asset:** BESS 10 MW / 20 MWh. Every day starts at 50% state of charge, so days are independent. Full assumptions at the end.
- **Physical dispatch:** in delivery order. Once a quarter-hour's gate closes, the battery follows its final position as closely as its power, state of charge and cycle budget allow, and every later decision starts from what it actually did. A day can therefore end off the 50% target, and that energy is valued at the day's mean day-ahead price, net of the efficiency loss (B3: 0.07 MWh/day off target on average, net value 0.6 EUR/day).
- **Intervals:** 95% percentile intervals from a circular block bootstrap that resamples runs of 7 consecutive delivery days (2000 resamples, seed 20261209). Benchmarks run on the same days, so differences are paired by day.
- **What this cannot show:** OMIE publishes trades, not orders. Every fill model is an assumption about how an order would have filled against the recorded trades. None sees the order book.

## Headline

The headline strategy (B3: day-ahead schedule, then rolling re-optimisation in the continuous market with taker fills) earns **90.3k EUR/MW/yr** (95% CI 82.7k to 97.9k).
That is 24.0k (22.5k to 25.6k) more than day-ahead alone, and the interval excludes zero.
The same decision rule with naive fills (M0: the whole order at the next window's VWAP, no size limit) reports 145.3k EUR/MW/yr, 61.0% more (55.1k EUR/MW/yr): the gap between what most backtests do and the taker model.
B3 earns 104.6% of B5. B5 knows every price in advance but trades each quarter-hour once, at its realised ID3_gct, without costs.
B3 - B5 = 4.0k EUR/MW/yr (95% CI 1.1k to 6.6k), so B5 is not an upper bound here: a strategy that re-trades through the session can sell high and buy back low within a contract, which a single trade at one index price cannot.

| Benchmark | EUR/MW/yr | 95% CI | Cycles/day | Discharged MWh/day | Daily P&L P5 | P95 | Worst day | Residual imbalance MWh/day | Execution cost EUR/MWh |
|---|---|---|---|---|---|---|---|---|---|
| B0 day-ahead only (ex post) | 66.3k | 59.6k to 73.2k | 1.58 | 29.6 | 461 | 3,355 | 199 | 0.000 | n/a |
| B1 B0 + intraday auctions (ex post) | 77.7k | 70.6k to 85.0k | 1.79 | 33.6 | 686 | 3,737 | 314 | 0.003 | n/a |
| B2 B0 + continuous, M0 naive fills | 145.3k | 136.9k to 154.0k | 1.87 | 35.1 | 1,984 | 6,320 | 1,279 | 0.013 | 1.32 |
| B3 B0 + continuous, M1 taker fills (headline) | 90.3k | 82.7k to 97.9k | 1.87 | 35.1 | 897 | 4,154 | 434 | 0.163 | 1.69 |
| B4 B0 + continuous, M2 passive fills | 74.0k | 67.3k to 80.8k | 1.82 | 34.2 | 633 | 3,532 | 380 | 1.214 | -0.83 |
| B4 B0 + continuous, M3 hybrid fills | 76.0k | 68.9k to 83.2k | 1.86 | 34.8 | 659 | 3,597 | 333 | 0.226 | 0.13 |
| B5 perfect foresight, one price per quarter-hour (ID3_gct), no costs | 86.3k | 79.1k to 93.6k | 1.98 | 37.1 | 818 | 3,890 | 251 | 0.004 | n/a |

## Continuous trading with taker fills adds 24.0k EUR/MW/yr over day-ahead alone. Naive fills would report 61.0% more than the taker model

![Continuous trading with taker fills adds 24.0k EUR/MW/yr over day-ahead alone. Naive fills would report 61.0% more than the taker model](figures/backtest_waterfall.png)

[Interactive version](figures/backtest_waterfall.html)

*2025-10-01 to 2026-09-10 · N = 345 delivery days · bars: EUR per MW per year. Whiskers: 95% block bootstrap. Hatched: not achievable*

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| B1 - B0 (auctions, ex post) | 11,489.08 | 10,767.52 to 12,219.03 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 - B0 (continuous, M1) | 24,002.72 | 22,491.21 to 25,580.16 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B4 M2 - B0 (passive) | 7,760.73 | 6,748.01 to 8,730.37 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B4 M3 - B0 (hybrid) | 9,747.22 | 8,908.25 to 10,577.50 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B2 - B3 (fill-model inflation) | 55,075.32 | 52,393.83 to 57,910.79 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| (B2 - B3) / B3 | 61.0% | 55.8% to 66.9% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 / B5 | 104.6% | 101.3% to 107.7% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 - B5 | 3,978.22 | 1,148.41 to 6,555.96 | 345 delivery days | 2025-10-01 to 2026-09-10 |

## Continuous trading beats day-ahead alone in every month

![Continuous trading beats day-ahead alone in every month](figures/backtest_monthly.png)

[Interactive version](figures/backtest_monthly.html)

*2025-10-01 to 2026-09-10 · N = 345 delivery days · each month annualised: P&L / MW / days x 365*


## 24.9% of taker fills come in the last hour before gate closure, 36.0% of passive fills

![24.9% of taker fills come in the last hour before gate closure, 36.0% of passive fills](figures/backtest_fills.png)

[Interactive version](figures/backtest_fills.html)

*2025-10-01 to 2026-09-10 · N = 345 delivery days · buckets include their upper edge · positive cost: worse than the mark*

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| B3 filled / ordered energy | 13.3% | 12.9% to 13.7% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| M2 filled / ordered energy | 4.7% | 4.5% to 4.8% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| M3 filled / ordered energy | 5.6% | 5.4% to 5.7% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 energy traded after day-ahead (MWh/day) | 280.28 | 269.64 to 291.57 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B2 energy traded after day-ahead (MWh/day) | 1,104.65 | 1,069.11 to 1,138.64 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 execution cost incl. fee (EUR/MWh) | 1.69 | 1.63 to 1.76 | 345 delivery days | 2025-10-01 to 2026-09-10 |

## Where the continuous value comes from

B3 pays 1.69 EUR/MWh against the mark (half-spread, impact and fee). Measured against the trades that followed, as side x (reference - fill price) per MWh filled, its fills come to 0.22 EUR/MWh against the VWAP of the trades printed in the fill window and 1.39 EUR/MWh against the contract's ID1_gct. These are ex post measures, never decision inputs. The price kept moving the way B3 traded, so a fill was worth more at gate closure than it cost. Repeated over 280 MWh traded a day against 35 MWh of physical throughput, this is where B3's continuous value comes from, and why B3 can beat B5, which trades each contract once at ID3_gct. Trade data cannot split this into reversion of prices that overshot and bid-ask bounce (a mark sitting at the bid when the LP buys, so the true offer was a full spread away). With no order book, the half-spread is the assumption to stress. At 2 times the estimated half-spread, B3 - B0 is 18.6k EUR/MW/yr (95% CI 17.3k to 20.0k) against 24.0k at the estimate.

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| B3 cost against the mark, incl. fee (EUR/MWh) | 1.69 | 1.63 to 1.76 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 fill against the fill window's VWAP (EUR/MWh) | 0.22 | 0.12 to 0.32 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| B3 fill against ID1_gct (EUR/MWh) | 1.39 | 1.22 to 1.57 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| M2 (passive) fill against ID1_gct (EUR/MWh) | -0.01 | -0.28 to 0.24 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| M3 (hybrid) fill against ID1_gct (EUR/MWh) | 0.06 | -0.15 to 0.27 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| M0 (naive) fill against ID1_gct (EUR/MWh) | 1.71 | 1.62 to 1.80 | 345 delivery days | 2025-10-01 to 2026-09-10 |

## Execution price

M1 prices a taker fill from the mark, the VWAP of the 15 minutes before the decision, but the volume it takes comes from the trades in the 15 minutes after it. In a fast market that is liquidity at a price that may already be gone. Priced instead from the last trade before the decision, B3 - B0 is 23.4k EUR/MW/yr (95% CI 21.8k to 24.9k), and from the VWAP of the trades in the fill window it is 4.4k (95% CI 3.2k to 5.7k), against 24.0k from the mark. The decision rule, half-spread, impact and fees are the same in all three. Pricing at the window instead of the mark costs B3 19.6k EUR/MW/yr (95% CI 18.1k to 21.1k). Pricing from the last trade instead of the mark changes B3 by 0.6k (95% CI 0.2k to 1.1k), so the lag of the mark is not what matters. What matters is how the price moves after the decision, while the order would be working. Most of the uplift at the mark rests on the execution-price model. The three are scenarios, not bounds. A real taker fills against the order book when its order arrives and could do better or worse than any of them, which trade data cannot show. The intervals measure how much the result varies across days, not how far the fill model may be off.

## Sensitivities

One setting at a time around the defaults. Everything else as in the assumptions table. B0 changes only with the asset settings (duration, fee, degradation).

| Parameter | Value | B3 EUR/MW/yr | 95% CI | B3 - B0 EUR/MW/yr | 95% CI |
|---|---|---|---|---|---|
| Degradation (EUR/MWh discharged) | 0 | 95.0k | 87.5k to 102.7k | 24.2k | 22.6k to 25.9k |
| Degradation (EUR/MWh discharged) | 4 (default) | 90.3k | 82.7k to 97.9k | 24.0k | 22.5k to 25.6k |
| Degradation (EUR/MWh discharged) | 8 | 85.2k | 77.7k to 92.9k | 23.1k | 21.6k to 24.6k |
| Duration (h, at 10 MW) | 1 | 51.8k | 47.7k to 56.0k | 16.0k | 14.9k to 17.1k |
| Duration (h, at 10 MW) | 2 (default) | 90.3k | 82.7k to 97.9k | 24.0k | 22.5k to 25.6k |
| Duration (h, at 10 MW) | 4 | 145.1k | 131.0k to 159.8k | 29.0k | 27.3k to 31.1k |
| Fee (EUR/MWh per side) | 0 (default) | 90.3k | 82.7k to 97.9k | 24.0k | 22.5k to 25.6k |
| Fee (EUR/MWh per side) | 0.1 | 89.2k | 81.7k to 96.9k | 23.2k | 21.7k to 24.7k |
| Fee (EUR/MWh per side) | 0.3 | 87.2k | 79.7k to 94.9k | 21.7k | 20.2k to 23.2k |
| Half-spread (x the estimate) | 1 (default) | 90.3k | 82.7k to 97.9k | 24.0k | 22.5k to 25.6k |
| Half-spread (x the estimate) | 1.5 | 87.3k | 79.8k to 94.9k | 21.0k | 19.6k to 22.4k |
| Half-spread (x the estimate) | 2 | 84.9k | 77.5k to 92.6k | 18.6k | 17.3k to 20.0k |
| Participation cap π | 0.05 | 86.5k | 79.0k to 94.2k | 20.2k | 19.0k to 21.5k |
| Participation cap π | 0.1 (default) | 90.3k | 82.7k to 97.9k | 24.0k | 22.5k to 25.6k |
| Participation cap π | 0.25 | 92.1k | 84.4k to 99.9k | 25.9k | 24.1k to 27.8k |
| Decision step Δ (min) | 5 | 91.3k | 83.7k to 99.2k | 25.0k | 23.4k to 26.6k |
| Decision step Δ (min) | 15 (default) | 90.3k | 82.7k to 97.9k | 24.0k | 22.5k to 25.6k |
| Decision step Δ (min) | 60 | 84.5k | 77.1k to 92.1k | 18.2k | 17.0k to 19.6k |
| Taker fill priced from | last | 89.6k | 82.2k to 97.3k | 23.4k | 21.8k to 24.9k |
| Taker fill priced from | mark (default) | 90.3k | 82.7k to 97.9k | 24.0k | 22.5k to 25.6k |
| Taker fill priced from | window | 70.7k | 63.2k to 78.3k | 4.4k | 3.2k to 5.7k |

## Imbalance at its expected cost (B3_EXP)

B3_EXP is B3 with one change: its decisions price a position left open at the mark plus the expected cost of staying short (short imbalance price - ID1_gct) or minus that of staying long (ID1_gct - long imbalance price), instead of the 10,000 EUR/MWh penalty. The expected costs are means by local delivery hour over the 90 delivery days ending 2 days before the day traded (REE publishes imbalance prices after delivery), floored at 0 EUR/MWh. The battery still follows its positions as closely as it physically can, and both variants are settled at the published imbalance prices.

B3_EXP leaves 4.32 MWh/day open against 0.163 for B3, and earns less: -1.7k EUR/MW/yr (95% CI -2.9k to -0.6k, 345 delivery days, 2025-10-01 to 2026-09-10). Leaving a position open because its expected imbalance cost looks small does not pay: the penalty rule, which closes every position it can, earns more.

The difference splits in two. Imbalance prices beyond ID1_gct on the energy left open account for 0.4k EUR/MW/yr (95% CI -0.3k to 1.1k). The trading itself, with open energy valued at ID1_gct, for -2.1k (95% CI -3.0k to -1.2k). Per MWh left open, the premium came to -2.22 EUR/MWh against the 0.48 the decisions expected. Most of the loss is therefore not the imbalance price: it sits in the price moves between a decision to leave energy open and gate closure, which a premium measured against ID1_gct does not price. Energy left open stays exposed to the market until gate closure, and on these data that exposure cost more than closing would have.

| Statistic | Value | 95% CI | N |
|---|---|---|---|
| B3_EXP, EUR/MW/yr | 88.6k | 80.7k to 96.7k | 345 delivery days |
| B3_EXP - B3, EUR/MW/yr | -1.7k | -2.9k to -0.6k | 345 delivery days |
|   of which imbalance prices beyond ID1_gct, EUR/MW/yr | 0.4k | -0.3k to 1.1k | 345 delivery days |
|   of which trading, open energy valued at ID1_gct, EUR/MW/yr | -2.1k | -3.0k to -1.2k | 345 delivery days |
| B3_EXP residual imbalance, MWh/day | 4.32 | 3.41 to 5.19 | 345 delivery days |
| B3 residual imbalance, MWh/day | 0.16 | 0.12 to 0.21 | 345 delivery days |
| B3_EXP: imbalance cost beyond closing at ID1_gct, EUR/MWh (realised) | -2.22 | -6.70 to 2.10 | 345 delivery days |
| B3_EXP: the same, as its decisions expected it, EUR/MWh | 0.48 | 0.36 to 0.64 | 345 delivery days |

## Spread estimates and the fallback

55.7% of consecutive trades in a contract print at the same price, and 67.1% share a one-second timestamp: one aggressive order filling several resting orders. The SPEC fallback, the median |price change| of pairs under 60 s apart, is therefore 0.00 EUR/MWh, which would make trading free whenever the Roll estimator is undefined. The fallback used is the median over the pairs whose price changed, 0.52 EUR/MWh over the window (setting `costs.fallback_statistic` in `config/backtest/default.yaml`).
The Roll estimator itself prices 42.5% of the tradable contract-steps. The rest use the fallback by minutes to gate closure (`reports/backtest/ticks_by_bucket.csv`).

| Statistic | Value | 95% CI | N | Window |
|---|---|---|---|---|
| Consecutive trades at the same price | 55.7% | 54.9% to 56.5% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Consecutive trades in the same second | 67.1% | 66.5% to 67.7% | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Median \|change\|, all pairs (EUR/MWh) | 0.00 | 0.00 to 0.00 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Median \|change\|, price-changing pairs (EUR/MWh) | 0.52 | 0.50 to 0.55 | 345 delivery days | 2025-10-01 to 2026-09-10 |
| Tradable steps priced by Roll | 42.5% | 41.4% to 43.6% | 345 delivery days | 2025-10-01 to 2026-09-10 |

## Reading the benchmarks

- **Ex post benchmarks.** B0 trades the day-ahead price as a price taker. B1 then re-optimises at the realised IDA1-3 clearing prices. Neither could be executed exactly like this: a bid sets or meets a price it does not know in advance.
- **One decision rule.** B2, B3 and both B4 variants place the same orders given the same state. Only fills differ. The rule prices trades with the taker cost (half-spread + fee), so the passive variants are not optimised for passive execution.
- **Residual imbalance.** Partial fills can leave the schedule unbalanced at gate closure. The LP keeps it near zero with a large penalty. Whatever remains is settled as in the assumptions table and reported per benchmark in the scorecard. For B3, 100.0% of the residual imbalance (0.163 MWh/day) was settled at published imbalance prices, at a cost of 9.1 EUR/day.
- **Auction prices.** 45 auction-days have no price. OMIE published no result (the file holds only `MARGINALPIBC;` and `*`) for 43: 2025-10-08 IDA1, 2025-10-15 IDA1, 2025-10-27 IDA1, 2025-11-01 IDA1, 2025-11-14 IDA1, 2025-11-25 IDA1, 2025-11-30 IDA1, 2025-12-10 IDA1, 2025-12-31 IDA1, 2026-01-14 IDA1, 2026-01-15 IDA1, 2026-01-16 IDA1, 2026-01-20 IDA1, 2026-03-20 IDA1, 2026-04-01 IDA1, 2026-04-01 IDA3, 2026-04-16 IDA1, 2026-04-16 IDA2, 2026-04-17 IDA1, 2026-04-22 IDA2, 2026-04-22 IDA3, 2026-05-07 IDA1, 2026-05-14 IDA1, 2026-05-18 IDA1, 2026-05-21 IDA1, 2026-06-17 IDA1, 2026-06-19 IDA1, 2026-06-27 IDA1, 2026-07-16 IDA1, 2026-07-24 IDA1, 2026-07-30 IDA1, 2026-08-04 IDA1, 2026-08-05 IDA1, 2026-08-07 IDA1, 2026-08-09 IDA1, 2026-08-10 IDA1, 2026-08-11 IDA1, 2026-08-14 IDA1, 2026-08-18 IDA2, 2026-08-19 IDA1, 2026-08-27 IDA2, 2026-09-01 IDA1, 2026-09-05 IDA1. The file is missing on OMIE's server (HTTP 404, every version) for 2: 2026-03-17 IDA1, 2026-08-12 IDA1. B1 skips that auction on those days.
- **Fees.** OMIE charges no fee per MWh traded: OMIE operator fee 13.31 EUR per MW of available power per month from 2025-01-01 (117 EUR/MW/yr at 73% availability), then 14.36 EUR per MW of available power per month from 2026-01-01 (126 EUR/MW/yr at 73% availability) (reports/qa.md, section 14). A fee per MWh, as a representative or clearing member might charge, is priced in the sensitivity rows.
- **Checks.** Over every benchmark and day, cash recomputed from the trade rows differs from the running total by at most 1.8e-12 EUR, and the physical schedule differs from the net position plus imbalance by at most 1.1e-09 MWh.
- **Replay.** [replay_2026-03-11.html](replay_2026-03-11.html) replays the day with the largest mean |ID3_gct - day-ahead| (46.1 EUR/MWh): three contracts with one-minute trade prices, the mark, gate closure, halts, B3's orders and fills, and the state of charge.

## Assumptions

| Assumption | Value | Config |
|---|---|---|
| Asset | 10 MW / 20 MWh battery (2 h at full power) | `config/assets/bess_default.yaml` |
| Round-trip efficiency | 88%, split as sqrt = 93.8% each way | `config/assets/bess_default.yaml` |
| State of charge | 5% to 95%. Each day starts at 50%, and every plan aims to end it at 50% (missing that costs 1,000 EUR/MWh in the LP). Energy the battery still holds above or below that at the end of the day is valued at the day's mean day-ahead price, net of the efficiency loss (and of degradation for a surplus) | `config/assets/bess_default.yaml` and `config/backtest/default.yaml` (`strategy`, `settlement`) |
| Dispatch | quarter-hour by quarter-hour, in delivery order. Once a gate closes, the battery follows the final position as closely as its power, state of charge and cycle budget allow, and that quarter-hour is fixed for every later plan. Within a quarter-hour it may switch direction, but charge plus discharge never exceeds its rated power | `config/assets/bess_default.yaml` |
| Cycles | at most 2 per day (energy drawn from the cells / capacity) | `config/assets/bess_default.yaml` |
| Degradation | 4 EUR/MWh discharged | `config/assets/bess_default.yaml` |
| Fees | OMIE operator fee 13.31 EUR per MW of available power per month from 2025-01-01 (117 EUR/MW/yr at 73% availability), then 14.36 EUR per MW of available power per month from 2026-01-01 (126 EUR/MW/yr at 73% availability). No fee per MWh traded | `config/assets/bess_default.yaml` |
| Minimum order | 0.1 MW (orders are rounded down) | `config/assets/bess_default.yaml` |
| Reference zone | ES | `config/backtest/default.yaml` (`reference_zone`) |
| Decision steps | every 15 min (UTC grid) from contract opening to the last gate closure. No orders during auction halts. A decision at t sees only trades before t | `config/backtest/default.yaml` (`replay`) |
| Mark | VWAP of the last 15 min before t, else the last trade, else day-ahead. A contract whose last trade is older than 60 min is not traded | `config/backtest/default.yaml` (`mark`) |
| Half-spread | Roll estimator on trade-to-trade price changes over the last 60 min (at least 10 pairs, negative autocovariance), otherwise the median \|price change\| of price-changing pairs under 60 s apart, by minutes to gate closure, from the 14 delivery days ending 2 days before the traded day | `config/backtest/default.yaml` (`costs`) |
| Volatility sigma | std of trade-to-trade price changes over the same window (at least 10), else the same kind of fallback | `config/backtest/default.yaml` (`costs`) |
| Fill models | M1 price = mark ± (half-spread + kappa sigma sqrt(q/V)), kappa = 1. Fills at most π = 10% of the volume V in [t, t + Δ), M2 passive limit at mark ∓ half-spread, M3 switches to M1 30 min before gate closure | `config/backtest/default.yaml` (`fills`) |
| Order rule | re-solve the LP each step. Send the change only if it beats doing nothing by more than 2 EUR after costs | `config/backtest/default.yaml` (`strategy`) |
| Imbalance | LP penalty 10,000 EUR/MWh. settled residual at REE's published imbalance prices per 15 min (e·sios: a long position receives the up price, a short one pays the down price, P.O. 14.4). Where none is published, a proxy: short pays max(DA, ID1_gct) + 20, long receives min(DA, ID1_gct) - 20 EUR/MWh | `config/backtest/default.yaml` (`strategy`, `settlement`) |
| Expected-imbalance variant (B3_EXP) | B3 whose decisions price an open position at the mark ± its expected imbalance premium against the late price (id1_gct), by local delivery hour, from the 90 delivery days ending 2 days before the day traded, floored at 0 EUR/MWh. Dispatch and settlement as B3 | `config/backtest/default.yaml` (`sensitivities`) |
| Sensitivities | π 0.05 / 0.1 / 0.25. Δ 5 / 15 / 60 min. Duration 1 / 2 / 4 h. Fee 0 / 0.1 / 0.3. Degradation 0 / 4 / 8. Half-spread x 1 / 1.5 / 2. Taker fill priced from mark / last / window | `config/backtest/default.yaml` (`sensitivities`) |
