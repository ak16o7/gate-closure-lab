# Methodology

How every number in this repository is produced. Parameters are read from `config/`. Results are in `reports/results.json` and the reports.

## Data

- **Source:** OMIE's public trade files (every continuous trade with contract, both sides' agent, unit and zone, price, quantity and match time), day-ahead and IDA prices, and OMIE's per-period continuous statistics, fetched by one downloader (rate-limited, cached, with a SHA-256 manifest).
- **REE e·sios (optional):** peninsular imbalance prices per 15-minute settlement period and REE's hourly demand, wind and solar forecasts at two horizons (D+1, H+3), fetched by the same downloader with a personal token (QA report, section 18).
- **Canonical schema:** each trade gets UTC delivery times, its gate closure from `config/markets/*.yaml`, minutes to gate closure, and flags for cross-border, ES-PT and same-agent trades ([SPEC](SPEC.md), section 3.1). Units are in column names.
- **Time:** OMIE prints local times without a fold marker. In the repeated autumn hour a timestamp is resolved by feasibility (contract opening ≤ t ≤ gate closure). If both folds are feasible the trade is flagged ambiguous and left out of time-sensitive statistics. Counts are in [reports/qa.md](../reports/qa.md).
- **Unit of `Cantidad`:** MW, confirmed against OMIE's published continuous totals (QA report, section 11).
- **Validation anchor:** golden tests rebuild OMIE's published per-period VWAP, maximum and minimum from the trades. They need OMIE's raw files, which are never committed, so they run after `make data` and are skipped on a fresh clone and in CI.

## Indices

- **ID3_gct / ID1_gct:** VWAP of a contract's trades in the last 180 / 60 minutes before its gate closure.
- **ID3_del / ID1_del:** the delivery-relative windows EPEX uses. In Iberia, gate closure comes before the last hour before delivery, so ID1_del is undefined.

## Statistics

- **Intervals:** 95% percentile intervals from a circular block bootstrap that resamples runs of 7 consecutive delivery days (2,000 resamples, seed 20261209). Trades within a day are dependent, and results carry over from one day to the next.
- **N and window** accompany every statistic in `results.json`.
- **Fitted models** are evaluated walk-forward by month (expanding window, first test month after 2 months). In-sample fits are never reported as performance.
- **Price changes** are in €/MWh. Prices can be negative, so no log returns.

## Microstructure analytics

The analytics report ([reports/analytics.md](../reports/analytics.md)) covers:

- volume and price variability against minutes to gate closure
- indices measured from gate closure (ID3_gct, ID1_gct)
- efficiency: does the price path predict ID3_gct?
- the continuous market around the IDA halts
- cross-border coupling
- concentration of agent volume (HHI, published only as aggregates)
- with e·sios data, how much REE's forecast revisions (H+3 - D+1, residual load = demand - wind - solar) explain of ID3_gct - DA, scored walk-forward like the efficiency model
- with e·sios data, the outside option per quarter-hour: short imbalance price - ID1_gct (what staying short cost against buying late) and ID1_gct - long imbalance price (what staying long cost against selling late)

## Backtest

- **Asset:** 10 MW / 20 MWh, round-trip efficiency 88%. Each day starts at 50% state of charge, so days are independent.
- **Physical dispatch:** in delivery order. Once a quarter-hour's gate closes its position is final, and the battery follows it as closely as its power, state of charge and cycle budget allow. Within a quarter-hour it may charge and discharge, but never more than its rated power in total. That quarter-hour is then fixed, so every later decision starts from what the battery actually did, and a test checks that its state at t does not change when every trade after t is deleted. Plans aim to end the day at 50% (a soft target with a 1,000 €/MWh penalty in the LP). What the battery still holds above or below that at the end of the day is valued at the day's mean day-ahead price, net of the efficiency loss (and of degradation for a surplus).
- **Replay:** a decision every 15 minutes from the contracts' opening to the last gate closure. A decision at t sees only trades before t. A truncation-invariance test (deleting every trade after t changes nothing before t) enforces it.
- **Mark:** VWAP of the last 15 minutes, else the last trade. Contracts whose last trade is older than 60 minutes are not traded.
- **Costs:** half-spread from the Roll estimator over 60 minutes, with a fallback by minutes-to-gate-closure bucket from the 14 delivery days ending 2 days before the traded day (the day before is still trading). Impact κσ√(q/V). OMIE's fixed operator fee per MW of available power (it charges no fee per MWh, QA report, section 14).
- **Fill models:** M0 naive (all at the window VWAP, no size limit). M1 taker (mark ± half-spread + impact, at most 10% of window volume). M2 passive (a limit at mark ∓ half-spread fills only against trades printing through it). M3 hybrid (M2 until 30 minutes before gate closure, then M1). Sensitivity: M1 priced from the last trade before t, or from the VWAP of the fill window itself, instead of the mark. The fill window of a decision at t is [t, t + 15 min), cut at gate closure. The SPEC writes (t, t + Δ]. With that form a trade stamped exactly at the next decision time would fill an order of the earlier decision, so what happened before that time would depend on a trade not yet printed. The truncation test covers this tie.
- **Decision rule:** a HiGHS LP re-optimises the schedule over all open contracts (rolling intrinsic) and sends orders only if the plan beats holding by more than 2 € after estimated costs.
- **Benchmarks:** B0 day-ahead only (ex post, price taker). B1 adds the IDAs at their realised prices. B2, B3 and B4 add the continuous market under M0, M1, and M2/M3. B5 perfect foresight with one price per quarter-hour (the realised ID3_gct) and no costs. It is a reference, not a ceiling, because re-trading a contract as its price moves can earn more.
- **B3_EXP (sensitivity):** B3 whose decisions price a position left open at the mark ± its expected imbalance premium (by local delivery hour, from earlier days only) instead of the penalty. Dispatch and settlement as B3 ([reports/backtest.md](../reports/backtest.md)).
- **Settlement:** residual imbalance at REE's published imbalance prices (e·sios, 15-minute settlement periods). A long position receives the up price, a short one pays the down price (P.O. 14.4, QA report, section 18).
- **Accounting:** cash recomputed from the fills must equal the running total, and the physical schedule must equal the net position plus imbalance, every day.

## Participant flow

- **Archetypes** from OMIE's register of offering units (technology of each unit), mapped in `config/flow.yaml`. The blank side of a cross-border trade is its own group.
- **Markouts:** side x (VWAP of the contract in t + h ± 2.5 min - price) for h in 5, 15, 30 minutes, a window that starts after the trade. Volume-weighted, by archetype and minutes-to-gate-closure bucket. Where t + h is after gate closure the SPEC compares with ID1_gct instead. That average can include the trade itself, so it is reported apart, never pooled.
- **Disclosure rule:** a group or cell is published only with at least 5 agents and no agent above 50% of its volume. Where published totals would let a reader solve for an empty cell (every hour's net positions sum to zero, for example), further cells are left empty until none can be.

## Portability

Market rules live in `config/markets/*.yaml` (gate closure by scope and date, products, halts, imbalance). The German spec, the EPEX adapter and the quarter-hour position ledger are described in [porting_to_germany.md](porting_to_germany.md).
