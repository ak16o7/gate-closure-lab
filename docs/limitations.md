# Limitations

Stated bluntly, so nobody has to find them.

1. **No order book.** OMIE publishes trades, not orders. Spreads are estimated from trade-to-trade price changes, and every fill model (M0-M3) is an assumption about how an order would have met the tape. Nothing here can say who was the aggressor. Taker fills filled 13.3% of ordered energy (95% CI 13.0% to 13.6%).
2. **Ex-post auction legs.** B0 and B1 trade the day-ahead and intraday auctions as price takers at the realised clearing prices. No bid could do exactly that.
3. **The unit of `Cantidad`.** Settled as MW: OMIE's published totals match the summed quantities with a pooled ratio of 1.0004 over 576 quarter-hours. Single quarter-hours differ by a few tenths of a MW for undocumented reasons.
4. **The cross-border interpretation.** A trade side with agent, unit and zone all blank is read as a foreign counterparty via SIDC. It is consistent with the data but not validated (ENTSO-E flows need a token). It touches 48.1% of volume, so every cross-border figure is labelled a hypothesis.
5. **Publication lag.** OMIE publishes trade files with a lag (SPEC, section 0); the newest complete delivery day in this run is 2026-09-10. Nothing here is live.
6. **Fill-model and cost assumptions.** Participation cap, impact coefficient, hysteresis and the hybrid switch are parameters, not estimates (`config/backtest/`). OMIE's exchange fee was not found in a primary source; the fee is a placeholder. Imbalance is settled at a proxy, not at ESIOS prices.
7. **B5 is not a bound.** Perfect foresight at ID3_gct ignores that trades print around ID3_gct; B3 captures 102.6% of it (95% CI 99.8% to 105.6%).
8. **Markouts are defined only where the contract trades near t + h.** At +15 min, 71.0% of solar volume has a reference price; the rest is not known to behave the same.
9. **The unit register is a snapshot.** OMIE lists today's units; units retired earlier count as unregistered. A unit's technology does not say how its owner trades.
10. **OMIE data terms.** Free use with the source cited and the content respected; no redistribution licence. Only aggregated, derived statistics are published (QA report, section 13).
11. **Optional inputs not used.** `ENTSOE_TOKEN`, `ESIOS_TOKEN` were not set: the DE-LU day-ahead comparison and the forecast-revision regression that would explain ID3_gct - DA are not built.
12. **Germany is not tested on real data.** The EPEX adapter runs on a synthetic fixture; EPEX trade files are sold by subscription ([porting_to_germany.md](porting_to_germany.md)).
13. **Static charts.** Static PNG export needs a working Chromium browser; charts without one are published as interactive HTML.
