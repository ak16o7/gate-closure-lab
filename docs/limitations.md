# Limitations

Stated bluntly, so nobody has to find them.

1. **No order book.** OMIE publishes trades, not orders. Spreads are estimated from trade-to-trade price changes, and every fill model (M0-M3) is an assumption about how an order would have met the tape. Nothing here can say who was the aggressor. Taker fills filled 13.3% of ordered energy (95% CI 13.0% to 13.6%).
2. **Ex-post auction legs.** B0 and B1 trade the day-ahead and intraday auctions as price takers at the realised clearing prices. No bid could do exactly that.
3. **The unit of `Cantidad`.** Settled as MW: OMIE's published totals match the summed quantities with a pooled ratio of 1.0004 over 576 quarter-hours. Single quarter-hours differ by a few tenths of a MW for undocumented reasons.
4. **The cross-border interpretation.** OMIE's file names no counterparty outside MIBEL: such a side has agent, unit and zone all blank. Rebuilt that way, the store matches OMIE's published export, import and internal volumes to within 0.03 GWh (1 month checked; QA report, section 17). Which foreign zone the counterparty is in stays unknown, and flows are not checked against ENTSO-E data. Cross-border trades carry 48.1% of volume.
5. **Publication lag.** OMIE publishes trade files with a lag (SPEC, section 0); the newest complete delivery day in this run is 2026-09-10. Nothing here is live.
6. **Fill-model and cost assumptions.** Participation cap, impact coefficient, hysteresis and the hybrid switch are parameters, not estimates (`config/backtest/`). OMIE's fee is the regulated one, fixed per MW (QA report, section 14); a representative's or clearing fee per MWh is only a sensitivity, and the system operator's charges are left out. Residual imbalance is settled at REE's published imbalance prices (e·sios, 15-minute settlement periods). REE revises its imbalance prices at each settlement; recent months are provisional and are fetched again until they settle (`config/sources/esios.yaml`).
7. **B5 is not a bound.** Perfect foresight at ID3_gct ignores that trades print around ID3_gct; B3 captures 103.9% of it (95% CI 101.0% to 106.9%).
8. **Markouts are defined only where the contract trades near t + h.** At +15 min, 71.0% of solar volume has a reference price; the rest is not known to behave the same.
9. **The unit register is a snapshot.** OMIE lists today's units; units retired earlier count as unregistered. A unit's technology does not say how its owner trades.
10. **OMIE data terms.** Free use with the source cited and the content respected; no redistribution licence. Only aggregated, derived statistics are published (QA report, section 13).
11. **Forecasts without vintages.** REE keeps one value per hour and forecast horizon, not the versions in between, so a revision is H+3 - D+1. H+3 is made three hours before the hour, inside the ID3 window: the revision explains the late price and is not a signal a desk had when the window opened. Peninsular Spain only; Portugal's forecasts are not used.
12. **Germany is not tested on real data.** The EPEX adapter runs on a synthetic fixture; EPEX trade files are sold by subscription ([porting_to_germany.md](porting_to_germany.md)).
13. **Static charts need a browser.** PNG export runs a Chromium-based browser (Chrome, or the one `BROWSER_PATH` names); without one, the HTML pages still carry every chart.
