# Data QA report

**Status: Phase 0 (scaffold).** No market data has been downloaded or parsed yet. From Phase 1 on, `gateclosure qa` regenerates this file from the Parquet store; until then it tracks what Phase 1 must verify.

## SPEC §2 facts: verification status

| SPEC | Fact to re-verify on the full dataset | Status |
|---|---|---|
| §2.1 | Monthly `trades_YYYYMM.zip` from 2018-06; daily `trades_YYYYMMDD.1` inside; publication lag of about 90 days | not verified (Phase 1) |
| §2.2 | latin-1, `;` separator, decimal comma, CRLF, trailing `;`, final `;`-only line; metadata line, blank line, header | not verified (Phase 1) |
| §2.2 | `Contrato` in Europe/Madrid local time; `A`/`B` suffix on the repeated autumn hour; 92/100 quarter-hours on DST days | not verified (Phase 1) |
| §2.2 | `Momento casación` local; no time part at midnight; no fold marker in the repeated hour | not verified (Phase 1) |
| §2.2 | Rows not ordered by time | not verified (Phase 1) |
| §2.2 | `Fecha` is the session date (22:00 D-1 to 22:00 D), so each delivery day spans two files | not verified (Phase 1) |
| §2.2 | Zone EIC codes; one side blank on a large share of trades, never both; same-agent trades with different units | not verified (Phase 1) |
| §2.2 | Only 15-minute contracts in Sept 2026 | not verified (Phase 1) |
| §2.3 | Hourly gate closure ("24 rounds"): all four quarter-hours stop 60 min before the delivery hour | not verified (Phase 1) |
| §2.3 | Continuous halts around IDA3 (about 09:59 to 10:20) and IDA2 (about 21:59 to 22:20) local; D+1 opens about 15:20 | not verified (Phase 1) |
| §2.4 | VWAP over trades with an ES leg reproduces `precios_pibcic` `MedioES`; maximum matches exactly | not verified (Phase 1 golden test) |
| §2.5 | Day-ahead hourly until 2025-09-30, quarter-hourly from 2025-10-01; IDA3 covers periods 49 to 96; `*`-only files mean no result; 404 returns HTML | not verified (Phase 1) |

## Unknowns that need a primary source before use

| Question | Why it matters | Status |
|---|---|---|
| Unit of `Cantidad`: MW or MWh | Every absolute volume and the BESS energy accounting | open |
| Which `marginalpdbc` price column is PT and which is ES | Day-ahead benchmark and every spread to day-ahead | open |
| OMIE terms of use for publishing derived data | What the README, reports and charts may contain | open |
| OMIE exchange and clearing fees | Backtest cost assumptions (placeholder if not found) | open (Phase 3) |
| Go-live date of 96 continuous rounds | Versioned gate-closure rules; detect the switch empirically | open |

## Checks this report will carry from Phase 1

Rows and volume per day, duplicates, trades after gate closure (must be 0), period counts per day, detected halts, price range, missing days, ambiguous timestamps, the gate-closure regime per month, and the `Cantidad` unit decision with its source.
