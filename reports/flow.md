# Participant flow (Phase 4)

Produced by `gateclosure flow` on 2026-12-17. Every number below is read from `reports/results.json`. Tables are in `reports/flow/*.csv`. Results are published by archetype only: no firm, agent or unit appears.

- **Window:** complete delivery days 2025-03-19 to 2026-09-10 (N = 539 days). Trades with a leg in ES and a known timestamp.
- **Archetypes** come from OMIE's register of offering units (LISTA_UNIDADES, https://www.omie.es/en/list-agents, "List of units"), issued 2026-12-09 and fetched 2026-12-09, 4,210 units. Each unit is classified by its technology column (`config/flow.yaml`). The register covers 96.4% of the volume traded by Iberian agents, and the rest is "Units not in OMIE's register". The blank side of a cross-border trade is "Counterparties outside MIBEL (via SIDC)".
- **Disclosure rule:** a group or table cell is shown only if at least 5 agents trade in it and none holds more than 50% of its volume. Archetypes merged: none. Cells left empty: 4, counting those left empty only because published totals would otherwise give an empty cell away.
- **Self-trades** (same agent on both sides) move energy between one firm's units. They are left out of every flow statistic, and their share is reported per archetype.
- **Intervals:** 95% percentile intervals from a circular block bootstrap that resamples runs of 7 consecutive delivery days.
- **What this cannot show:** OMIE publishes trades, not orders, so nothing here says who was the aggressor. A unit's technology does not say how its owner trades it, and the register is today's list, so units retired earlier are unregistered.

## Findings

1. **Solar units sell ahead of a price rise.** 15 min after a solar unit sells, the contract trades higher: the sell legs' markout is -0.74 EUR/MWh (95% CI -0.93 to -0.56). Their buy legs lose too: -1.01 EUR/MWh (95% CI -1.26 to -0.79). *Implication:* solar flow is not informed flow. The side that buys from solar sellers gains that much before spread and fees, so a desk can quote tighter to it than to the market as a whole. *Caveat:* defined for 46.9% (45.4% to 48.2%) of solar volume (at least 15 min before gate closure, with a trade in the reference window). The undefined rest is not known to behave the same.
2. **Foreign flow is the informed side.** Counterparties across the border (via SIDC) gain +1.07 EUR/MWh (95% CI +0.98 to +1.18) within 15 min, and they take 25.1% (23.7% to 26.4%) of the volume in the last hour before gate closure. Markouts sum to zero across the two legs of a trade, so Iberian participants as a whole pay this. *Implication:* a local desk quoting into cross-border flow near gate closure should widen or skew its quotes. *Caveat:* markouts are gross of costs. Foreign means a blank side in OMIE's file, a counterparty outside MIBEL (reports/qa.md, section 17).
3. **Solar units buy back midday energy intraday.** For delivery at 11:00-16:59 they are net buyers: +156 MWh/day (95% CI +68 to +248), consistent with buying back day-ahead sales that their updated forecasts no longer support. *Implication:* midday shortfalls are bought intraday. A seller of midday energy, such as a battery discharging, meets a predictable buyer. *Caveat:* the register is a snapshot, and units tagged solar can belong to portfolios that also hold other assets.

## Archetypes

| Archetype | Agents | Share of volume | Share of last-60-min volume | Own volume in last hour | Buy share | Two-sided unit-contracts | Turnover | Volume for hours 11-16 | With a foreign counterparty | Self-trades |
|---|---|---|---|---|---|---|---|---|---|---|
| Solar units | 53 | 11.8% | 15.9% | 46.4% | 54.0% | 13.8% | 1.1 | 61.6% | 40.8% | 11.5% |
| Wind units | 24 | 11.8% | 14.6% | 42.5% | 52.9% | 18.9% | 1.2 | 26.5% | 34.6% | 13.6% |
| Hydro and storage units | 33 | 9.1% | 6.0% | 22.4% | 46.2% | 9.4% | 1.1 | 24.4% | 28.1% | 15.9% |
| Thermal units | 40 | 9.7% | 7.5% | 26.3% | 33.6% | 12.0% | 1.1 | 14.4% | 31.6% | 7.4% |
| Retail and trading units | 166 | 29.8% | 27.5% | 31.8% | 52.2% | 27.8% | 1.6 | 28.3% | 29.5% | 0.7% |
| Other registered units | 46 | 0.7% | 0.7% | 38.0% | 56.4% | 5.2% | 1.1 | 30.7% | 23.5% | 9.5% |
| Units not in OMIE's register | 55 | 2.8% | 2.8% | 34.9% | 51.0% | 21.3% | 1.2 | 30.8% | 32.5% | 6.5% |
| Counterparties outside MIBEL (via SIDC) | n/a | 24.4% | 25.1% | 35.5% | 51.7% | n/a | n/a | 38.8% | 100.0% | 0.0% |

Turnover is traded volume over the absolute net position per unit and contract: 1 means one-way trading, higher values mean round trips. Two-sided unit-contracts are those a unit both bought and sold.

## Counterparties outside MIBEL (via SIDC) gain +1.07 EUR/MWh within 15 min of trading, while thermal units lose 1.93

![Counterparties outside MIBEL (via SIDC) gain +1.07 EUR/MWh within 15 min of trading, while thermal units lose 1.93](figures/flow_markouts.png)

[Interactive version](figures/flow_markouts.html)

*2025-03-19 to 2026-09-10 · N = 539 delivery days · volume-weighted, both sides · whiskers: 95% block bootstrap*

markout_h = side x (reference_h - price), side +1 for a buy and -1 for a sell. Here reference_h is the contract's VWAP in [t + h - 2.5 min, t + h + 2.5 min], a window that starts after the trade. Positive: the price moved in the leg's favour. A trade less than h min before gate closure has no later price to compare with, so it has no markout at h.

| Archetype | +5 min (95% CI) | +15 min (95% CI) | +30 min (95% CI) | Defined at +15 min | Buy legs +15 | Sell legs +15 |
|---|---|---|---|---|---|---|
| Solar units | -0.74 (-0.84 to -0.65) | -0.89 (-1.03 to -0.77) | -0.81 (-1.01 to -0.62) | 46.9% | -1.01 | -0.74 |
| Wind units | -0.69 (-0.78 to -0.59) | -0.99 (-1.12 to -0.86) | -1.18 (-1.34 to -1.02) | 49.0% | -1.04 | -0.93 |
| Hydro and storage units | -0.61 (-0.82 to -0.37) | -0.90 (-1.12 to -0.65) | -1.33 (-1.59 to -1.10) | 43.1% | -0.89 | -0.91 |
| Thermal units | -1.20 (-1.48 to -0.93) | -1.93 (-2.26 to -1.59) | -2.35 (-2.68 to -2.05) | 46.0% | -2.12 | -1.84 |
| Retail and trading units | +0.59 (+0.47 to +0.72) | +0.91 (+0.74 to +1.08) | +1.12 (+0.94 to +1.30) | 41.6% | +1.09 | +0.71 |
| Other registered units | -1.51 (-2.07 to -1.06) | -1.31 (-1.89 to -0.85) | -1.29 (-1.79 to -0.87) | 45.8% | -1.53 | -1.04 |
| Units not in OMIE's register | -1.41 (-1.75 to -1.13) | -1.69 (-2.12 to -1.34) | -1.80 (-2.25 to -1.42) | 49.8% | -1.80 | -1.58 |
| Counterparties outside MIBEL (via SIDC) | +0.81 (+0.74 to +0.88) | +1.07 (+0.98 to +1.18) | +1.20 (+1.06 to +1.35) | 54.7% | +1.07 | +1.07 |

Markout at +15 min by minutes to gate closure at the trade (EUR/MWh, intervals in `reports/flow/markouts_by_bucket.csv`, '-' suppressed or no volume):

| Minutes to gate closure | Solar units | Wind units | Hydro and storage units | Thermal units | Retail and trading units | Other registered units | Units not in OMIE's register | Counterparties outside MIBEL (via SIDC) |
|---|---|---|---|---|---|---|---|---|
| 0-15 | - | - | - | - | - | - | - | - |
| 15-30 | -0.87 | -0.70 | -0.17 | -1.03 | +0.52 | -2.28 | -1.10 | +0.99 |
| 30-60 | -0.33 | -1.17 | -0.63 | -1.10 | +0.51 | -0.85 | -1.35 | +1.10 |
| 60-120 | -1.04 | -0.78 | -1.08 | -1.72 | +0.70 | -0.90 | -1.69 | +1.04 |
| 120-240 | -1.43 | -1.16 | -1.09 | -2.25 | +1.26 | -1.00 | -2.34 | +1.30 |
| 240-480 | -0.72 | -1.10 | -1.23 | -2.38 | +1.21 | -1.96 | -2.08 | +1.30 |
| 480+ | -0.94 | -0.88 | -0.93 | -2.87 | +1.31 | -0.93 | -1.63 | +0.52 |

For a trade less than 15 min before gate closure the SPEC compares the price with ID1_gct, the VWAP of the last hour, instead. That average can include trades made before the trade, and the trade itself, so it is not a later move. It is reported apart and never pooled with the markout:

| Archetype | Volume less than 15 min before gate closure | side x (ID1_gct - price), EUR/MWh (95% CI) |
|---|---|---|
| Solar units | 24.1% | -0.92 (-1.18 to -0.66) |
| Wind units | 13.2% | +1.99 (+1.68 to +2.30) |
| Hydro and storage units | 7.6% | +1.57 (+1.22 to +1.91) |
| Thermal units | 10.5% | +2.13 (+1.73 to +2.52) |
| Retail and trading units | 15.4% | -0.74 (-0.95 to -0.56) |
| Other registered units | 14.3% | -1.60 (-2.08 to -1.15) |
| Units not in OMIE's register | 12.8% | 0.00 (-0.51 to +0.49) |
| Counterparties outside MIBEL (via SIDC) | 14.2% | -0.06 (-0.32 to +0.20) |

## Retail and trading units carry 28% of the volume traded in the last 60 min before gate closure

![Retail and trading units carry 28% of the volume traded in the last 60 min before gate closure](figures/flow_last_hour.png)

[Interactive version](figures/flow_last_hour.html)

*2025-03-19 to 2026-09-10 · N = 539 delivery days · whiskers: 95% block bootstrap*

## Solar units are net buyers for delivery at 11:00-16:59, 156 MWh a day, after the day-ahead auction

![Solar units are net buyers for delivery at 11:00-16:59, 156 MWh a day, after the day-ahead auction](figures/flow_net_by_hour.png)

[Interactive version](figures/flow_net_by_hour.html)

*2025-03-19 to 2026-09-10 · N = 539 delivery days · blue: net buyer, red: net seller · blank: suppressed by the disclosure rule*

## By the last gate closure, solar units have net bought 344 MWh of the delivery day in the continuous market

![By the last gate closure, solar units have net bought 344 MWh of the delivery day in the continuous market](figures/flow_solar_path.png)

[Interactive version](figures/flow_solar_path.html)

*2025-03-19 to 2026-09-10 · N = 539 delivery days · mean over days of the cumulative net position · band: 95% block bootstrap*

## Register coverage by month

The register lists the units that exist today, so a unit retired before the snapshot counts as unregistered. Volume of registered units runs from 94.5% (2025-06) to 98.2% (2026-09).

| Month | Days | Volume of registered units | Technology in no list |
|---|---|---|---|
| 2025-03 | 13 | 96.1% | 0.0% |
| 2025-04 | 28 | 96.1% | 0.0% |
| 2025-05 | 31 | 95.8% | 0.0% |
| 2025-06 | 30 | 94.5% | 0.0% |
| 2025-07 | 31 | 95.7% | 0.0% |
| 2025-08 | 31 | 96.5% | 0.0% |
| 2025-09 | 30 | 96.0% | 0.0% |
| 2025-10 | 31 | 96.7% | 0.0% |
| 2025-11 | 30 | 95.0% | 0.0% |
| 2025-12 | 31 | 96.6% | 0.0% |
| 2026-01 | 31 | 96.0% | 0.0% |
| 2026-02 | 28 | 96.4% | 0.0% |
| 2026-03 | 31 | 96.3% | 0.0% |
| 2026-04 | 30 | 96.8% | 0.0% |
| 2026-05 | 31 | 96.8% | 0.0% |
| 2026-06 | 30 | 97.3% | 0.0% |
| 2026-07 | 31 | 97.6% | 0.0% |
| 2026-08 | 31 | 96.9% | 0.0% |
| 2026-09 | 10 | 98.2% | 0.0% |
