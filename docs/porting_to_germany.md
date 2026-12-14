# Porting to Germany

The engine is market-agnostic: market rules live in `config/markets/*.yaml`, venue files map onto one canonical schema through an adapter, and the replay, ledger, strategy and statistics read only the canonical schema and the MarketSpec. This note says what changes for DE-LU and what is still missing.

## Market rules on 2026-09-10 (`config/markets/de_lu.yaml`)

| Rule | Spain | Germany-Luxembourg |
|---|---|---|
| Venue | OMIE | EPEX |
| Market time | Europe/Madrid | Europe/Berlin |
| Products | 15 min | 60 min, 30 min, 15 min + blocks |
| Gate closure, cross-zonal | 60 min | 60 min |
| Gate closure, intrazonal | 60 min | 30 min |
| Gate closure, within a control area | n/a | 5 min |
| IDA halts | IDA1 15:00-15:20 (nothing halted), IDA2 22:00-22:20 (all trading), IDA3 10:00-10:20 (all trading) | IDA1 14:40-15:20 (cross-zonal only), IDA2 21:40-22:20 (cross-zonal only), IDA3 09:40-10:20 (cross-zonal only) |
| Contract opening | D-1 15:20 | not configured (no source) |
| Imbalance | 15 min, ESIOS (REE) imbalance price for the Spanish control area | 15 min, reBAP, uniform German imbalance price (netztransparenz.de) |

Sources, all read on 2026-12-10 and cited in [reports/qa.md](../reports/qa.md), section 16:

- Gate closures within Germany and the trade file: EPEX SPOT, *sFTP server file specifications* (March 2026 release), section 2.4.3, Continuous_Trades file, column TradePhase: continuous until 30 minutes before delivery, then trading within one control area until 5 minutes before (<https://www.epexspot.com/sites/default/files/download_center_files/EPEXSPOT_SFTP_file_specifications_2025-10a.pdf>).
- Cross-zonal gate closure: ACER Decision 11/2025 of 19 December 2025 moves it to 30 minutes from 1 January 2026 under Article 8(1) of Regulation (EU) 2019/943 as amended by Regulation (EU) 2024/1747, border by border and subject to derogations (<https://www.acer.europa.eu/sites/default/files/documents/Individual%20Decisions/ACER-Decision-11-2025-intraday-cross-zonal-gate-times.pdf>). The spec keeps the SPEC's parameter until a border's switch is confirmed.
- IDA halts: NEMO Committee, IDA information package, p. 4 (<https://www.nemo-committee.eu/assets/files/IDAs-information%20package-final-c0ca4ca554dd80597fdb286076f79017.pdf>). With several NEMOs in Germany, intrazonal continuous trading goes on. Cross-border allocation stops around each auction.
- Imbalance: reBAP, a symmetrical quarter-hourly price (<https://www.netztransparenz.de/BalancingCapacity/Imbalanceprice/Uniformimbalanceprice(reBAP)>).
- Bidding-zone code: ENTSO-E Transparency Platform (<https://transparencyplatform.zendesk.com/hc/en-us/articles/15885757676308>).

## The EPEX adapter (`src/gateclosure/adapters/epex.py`)

| EPEX column | Canonical column | Note |
|---|---|---|
| TradeId | trade_id | `EPEX:<TradeId>`, the two legs of a trade share it |
| Side | buy_area / sell_area | BUY and SELL legs are paired into one trade |
| Product | contract_label_raw | Hour, Half Hour, Quarter Hour, XBID, Intraday |
| DeliveryStart, DeliveryEnd | delivery_start_utc, delivery_end_utc | UTC in the file |
| ExecutionTime | trade_ts_utc | UTC with milliseconds, never ambiguous |
| DeliveryArea | buy_area, sell_area | control area DE1-DE4, sets the scope |
| TradePhase | (check) | CONT, SDAT (same control area) or AUCT |
| UserDefinedBlock | product length | a block may span several products |
| SelfTrade | is_self_trade | null if it cannot be determined |
| Price, Currency | price_eur_mwh | EUR only |
| Volume, VolumeUnit | energy_mwh, qty_mw | MWh, MW = MWh / product hours |
| RemoteTradeId, OrderId | (not used) | shared-order-book and order references |

What differs from OMIE, and how the adapter handles it:

- **Legs, not trades.** The file holds one row per leg. Legs with the same TradeId are paired. A leg alone has its counterparty in another market area or with another NEMO, which the file cannot distinguish: `is_cross_border` is null, and the intrazonal deadline, the later of the two possible ones, is used.
- **Scope from control areas.** Both legs in one control area: the 5-minute rule. In two German control areas: the 30-minute rule.
- **MWh, not MW.** EPEX states that all volumes are MWh, so power is volume divided by the product's hours. OMIE's `Cantidad` is MW.
- **UTC timestamps.** No fold disambiguation is needed, so the spec needs no contract opening time. None was found in a primary source.
- **No agent or unit codes.** EPEX publishes neither, so the participant-flow phase cannot run on German data. Markouts by archetype stay Iberian.
- **A partial view.** With several NEMOs, an EPEX file covers EPEX members' trades only, not the whole zone's continuous market.
- **Flag codes.** `UserDefinedBlock` is Y or N, as EPEX specifies for the same column of its historical orders file. Any other value is rejected. `SelfTrade` has three states (yes, no, not determinable) but no published codes: Y/N are read as yes/no, anything else as unknown.

## The quarter-hour ledger (`src/gateclosure/replay/ledger.py`)

German products overlap: an hour, its two half-hours and its four quarter-hours trade side by side, plus blocks. The ledger books every fill as quarter-hour legs (an hour is four legs, a half-hour two, a block as many as it spans) at the fill's power, and reads positions as of t from fills before t only. Gate closure comes from the MarketSpec by scope: once an hour has closed, its quarter-hours can still be traded until their own gate closures, and within one control area until 5 minutes before delivery. `tests/test_germany.py` checks this on a synthetic fixture with overlapping products, a block, a lone leg and a DST day.

## What is needed to run Germany for real

1. Licensed EPEX Continuous_Trades files under `data/raw/` (never committed, there is no polite downloader for paid data).
2. A store build that reads them with `read_continuous_trades` and `EpexTradesAdapter(load_market_spec("DE_LU"))`.
3. Day-ahead prices for DE-LU (ENTSO-E, with `ENTSOE_TOKEN`) and reBAP for settlement instead of the Iberian proxy.
4. A decision on the cross-zonal gate closure per border once the derogations are known.
