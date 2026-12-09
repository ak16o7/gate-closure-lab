# Gate Closure Lab: Project Specification

## 0. Mission

Build a public, reproducible research codebase that answers the question a continuous-intraday desk actually cares about:

> How much value can a flexible asset extract from the Iberian continuous intraday market (SIDC, operated locally by OMIE) **after realistic execution**, and what does the market's microstructure (liquidity, auctions, cross-border coupling, participant flow) tell a trader about where that value comes from?

Primary data: OMIE's public trade-level files. They list every continuous trade, including the buyer and seller agent and unit codes, and are published with a lag of roughly 90 days. Everything must be designed market-agnostic, so that the same engine runs on EPEX data for Germany through an adapter.

**Audience:** heads of intraday desks, quant traders and analysts at utilities, BESS optimisers and trading houses. They give the README about 60 seconds. In that time it must show the question, headline numbers with confidence intervals, how realistic the backtest is, and what is unique about the work.

**Core thesis that the whole repo argues:** continuous intraday is not a forecasting problem. It is a sequential decision problem with limited liquidity, a hard deadline (gate closure) and an outside option (imbalance settlement). The edge comes from information, flexibility and execution, not from charting the price.

## 1. Non-goals (do not build these)

- Deep-learning price forecasters judged by RMSE.
- Live trading, order routing, or anything that connects to an exchange.
- Claims about order books. We only have trades, so state this everywhere it matters.
- Dashboards of averages with no trading implication.
- Firm-level or agent-level tables, rankings or names in any public output.

## 2. Verified facts about the data

These facts were checked on samples in Dec 2026. Re-verify each one on the full dataset. If something contradicts this list, **report it at the next checkpoint. Do not silently "fix" it.**

### 2.1 Trades: source and files

- Listing page: `https://www.omie.es/en/file-access-list?dir=Transactions+made+in+the+continuous+intraday+market&parents=%2FContinuous+Intraday+Market%2F2.+Programmes&realdir=trades`
- Download: `https://www.omie.es/en/file-download?parents=trades&filename=trades_YYYYMM.zip`
- Monthly ZIPs exist from `201806` onward. The publication lag is about 90 days: on 2026-12-09 the newest file was `trades_202609.zip`, holding days 01–10, and it grows daily.
- Each ZIP holds one file per session day, named `trades_YYYYMMDD.1`.

### 2.2 Trades: format

- Encoding latin-1, separator `;`, decimal comma, CRLF line endings, a trailing `;` on every line, and a final line made only of `;`.
- Line 1 is metadata (issue timestamp, session date, title). Line 2 is blank. Line 3 is the header:
  `Fecha;Contrato;Agente compra;Unidad compra;Zona compra;Agente venta;Unidad venta;Zona venta;Precio;Cantidad;Momento casación;`
- `Contrato` has the form `YYYYMMDD HH:MM-YYYYMMDD HH:MM`, in local time (Europe/Madrid).
  - On the autumn DST day, the repeated hour carries a suffix: `20251026 02:00A-…` and `20251026 02:00B-…`. That day has 100 quarter-hours.
  - The spring DST day has 92 quarter-hours.
- `Momento casación` has the form `dd/mm/yyyy HH:MM:SS`, in local time.
  - At exactly midnight, the time part is missing (`dd/mm/yyyy`).
  - Inside the repeated DST hour, trade timestamps carry **no** A/B marker, so they are ambiguous.
- **Rows are not ordered by time.** Backward jumps of several hours occur. Never rely on row order.
- `Fecha` is the **session date**, not the delivery date. One session file holds the trades executed from 22:00 local on the previous day to 22:00 local (the IDA2 halts), for delivery on D and D+1. Every delivery day is therefore spread over two files.
- Zones are EIC codes: `10YES-REE------0` (ES) and `10YPT-REN------W` (PT).
  - On about 58% of trades, one side is entirely blank (agent, unit and zone). Working hypothesis: a foreign counterparty via SIDC, i.e. a cross-border trade.
  - Both sides are never blank.
  - Label the cross-border interpretation as a hypothesis unless you validate it.
- About 4.9% of trades (2.7% of volume) have the same agent on both sides, with different units.
- **The unit of `Cantidad` (MW or MWh) is not verified.** Determine it from OMIE's market rules or documentation before reporting any absolute volume. Name every column with its unit.
- In Sept 2026 only 15-minute contracts existed.

### 2.3 Gate closure and halts (observed Sept 2026)

- **All four quarter-hours of a delivery hour stop trading at the same moment: 60 min before the start of the delivery hour.** The last trades fall 60, 75, 90 and 105 min before the start of Q1, Q2, Q3 and Q4. This is the "24 rounds" regime.
- CNMC approved the move to 96 continuous rounds (gate closure per quarter-hour) on 2026-08-31. The go-live date is unknown.
  - Model gate-closure rules as **versioned, with effective dates**.
  - Detect the switch empirically: last trade per contract, grouped by quarter position.
- Continuous trading halts every day at about 09:59→10:20 and 21:59→22:20 local. These are IDA3 and IDA2. Spain and Portugal have a single NEMO, so the continuous market stops during the auctions.
- D+1 contracts start trading at about 15:20 local, after IDA1. Derive the opening rule empirically from the first trade per contract.

### 2.4 Validation anchor (proven, must become a regression test)

- `precios_pibcic_YYYYMMDD.1` uses the same download pattern with `parents=precios_pibcic`. It publishes, per delivery period, the maximum, minimum and weighted-average continuous price for ES, PT and MO.
- **The VWAP over all trades with at least one ES leg** (`Zona compra == ES` or `Zona venta == ES`) reproduces `MedioES` to within 0.005 €/MWh for all 96 periods of 2026-09-02. The maximum price matches exactly.
- Write this as a test for several days, and add the PT analogue. The test locks down the parser, the timezone handling and the VWAP definition.

### 2.5 Prices

- **Day-ahead**
  - File: `parents=marginalpdbc`, `filename=marginalpdbc_YYYYMMDD.1`.
  - Format: a `MARGINALPDBC;` line, then rows of `YYYY;MM;DD;period;priceA;priceB;`.
  - Hourly (24 periods) up to 2025-09-30. 15-minute from 2025-10-01: 96 periods, and 92 or 100 on DST days.
  - **Verify which column is PT and which is ES.** Find days where the two differ, and cross-check against the OMIE website or ENTSO-E.
- **Intraday auctions**
  - File: `parents=marginalpibc`, `filename=marginalpibc_YYYYMMDDSS.1`, with `SS` = `01`, `02`, `03` for IDA1, IDA2, IDA3.
  - IDA3 covers periods 49–96 only.
  - A file that contains only `MARGINALPIBC;` and `*` means there was no result for that session (seen for 2026-09-01, session 01).
- **Missing files** return HTTP 404 with an HTML body. The downloader must check the status **and** that the body is not HTML.
- **Mapping periods to time:** convert local midnight of the delivery day to UTC, then add (k−1)×15 min in absolute time (or ×60 min for hourly data). This is correct for days with 92, 96 or 100 periods. Never do wall-clock arithmetic.

### 2.6 Market regimes

| Date | Change |
|---|---|
| 2018-06 | SIDC (XBID) goes live for MIBEL, alongside six regional intraday auctions |
| 2024-06-13 | Pan-European intraday auctions (IDA1–3) start |
| 2025-03-19 | 15-minute products in the intraday market, including continuous |
| 2025-10-01 | 15-minute day-ahead |
| TBD | 96 continuous rounds |

- Backtests use **2025-10-01 → latest**, when both day-ahead and intraday are 15-minute.
- Microstructure analytics use **2025-03-19 → latest**.
- Comparisons over the long history are optional, and must always be split by regime.

## 3. Architecture

```
gate-closure-lab/
  pyproject.toml  uv.lock  Makefile  README.md  CLAUDE.md
  config/
    markets/es.yaml  pt.yaml  de_lu.yaml     # MarketSpec per bidding zone
    assets/bess_default.yaml                 # asset + cost assumptions
    backtest/default.yaml                    # windows, fill models, sensitivities
  src/gateclosure/
    spec.py              # pydantic MarketSpec, versioned gate-closure rules
    schema.py            # canonical schemas (polars)
    timeutil.py          # local<->UTC, DST folds, period->UTC
    ingest/              # downloader + parsers: omie_trades, omie_da, omie_ida, omie_cont_prices
    adapters/            # TradesAdapter protocol, OmieTradesAdapter, EpexTradesAdapter (stub)
    store.py             # parquet partitioned by delivery_date
    qa/                  # data-quality checks -> reports/qa.md
    analytics/           # term_structure, indices, efficiency, auctions, coupling, concentration
    replay/              # event-driven clock, per-contract market state (no look-ahead)
    execution/           # fill models M0..M3, spread and impact estimators
    strategy/            # bess_lp (HiGHS), rolling_intrinsic, benchmarks
    flow/                # archetypes, markouts, liquidity provision
    report/              # charts, results.json, README table injection
    cli.py               # typer: download, build, qa, analytics, backtest, flow, report
  tests/                 # unit + property tests on synthetic fixtures; golden tests on real samples (skipped in CI)
  docs/                  # SPEC.md, methodology.md, desk_memo.md, limitations.md, porting_to_germany.md
  data/                  # gitignored
  reports/               # generated; only aggregate outputs are committed
```

### 3.1 Canonical trade schema

All timestamps are timezone-aware UTC internally. Local time is used only at I/O and in plot labels.

`trade_id` (stable hash of the raw row), `session_date`, `delivery_start_utc`, `delivery_end_utc`, `contract_label_raw`, `trade_ts_utc`, `ts_ambiguous`, `price_eur_mwh`, `qty_<unit>`, `buy_area`, `sell_area`, `buy_agent`, `buy_unit`, `sell_agent`, `sell_unit`, `is_cross_border`, `xb_direction` (`export` / `import` / null, seen from Iberia: blank buyer means Iberia sells, i.e. export), `is_es_pt`, `is_self_trade`, `gate_closure_utc`, `minutes_to_gct`, `venue`.

### 3.2 MarketSpec

A pydantic model, loaded from YAML. It holds:

- timezone and area EIC codes;
- product durations;
- gate-closure rules with effective dates (per hour-round or per product; offset in minutes; scope: intrazonal, cross-zonal or within a control area);
- auction halts (times, and whether continuous trading halts);
- the contract opening rule;
- the imbalance settlement period;
- the imbalance price source.

Nothing market-specific may be hard-coded outside `config/markets/*.yaml`.

### 3.3 DST disambiguation of trade timestamps

- A trade must satisfy `contract_open ≤ ts ≤ gate_closure(contract)`. Use this constraint to choose fold 0 or fold 1.
- If both folds are feasible, set `ts_ambiguous = True` and exclude the trade from time-sensitive analytics.
- Report the counts in the QA report.

## 4. Phases

Each phase ends the same way:

1. Tests are green and the QA report and `reports/results.json` are updated.
2. Commit.
3. **STOP and print a short checkpoint summary:** key numbers, anything that contradicted Section 2, and open questions. Wait for my go-ahead.

### Phase 0: Scaffold

- uv project, ruff, mypy `--strict` on `src/`, pytest + hypothesis, pre-commit, Makefile, typer CLI skeleton.
- GitHub Actions CI with lint, types and tests on synthetic fixtures. CI has no network access.
- License: MIT, unless I say otherwise.
- `.gitignore` covers `data/` and `reports/private/`.

**Acceptance:** `make check` passes, and CI passes on a clean clone.

### Phase 1: Data layer

**Downloader**
- At most 1 request per second, retries with backoff.
- Cache under `data/raw/` with a manifest: sha256, bytes, HTTP status, fetched_at.
- Re-fetch only the newest month and anything incomplete.

**Parsers and store**
- Parsers for trades, day-ahead, IDA and `precios_pibcic`.
- Canonical schema, flags, gate-closure assignment from MarketSpec.
- Parquet store partitioned by delivery date.

**Synthetic fixtures** must reproduce every quirk in Section 2:
- latin-1 and decimal comma;
- timestamps with the time part missing;
- A/B contract labels;
- ambiguous fall-back timestamps;
- unordered rows;
- blank sides and self-trades;
- empty `*` auction files;
- HTML 404 pages.

**`reports/qa.md`** covers:
- rows and volume per day;
- duplicates;
- trades after gate closure (**must be 0**);
- period counts per day (92/96/100 for day-ahead);
- detected halts;
- price range;
- missing days;
- ambiguous timestamps;
- the gate-closure regime detected per month;
- the unit decision for `Cantidad`, with its source.

**Acceptance**
- The golden test against `MedioES` passes on at least 5 sample days.
- The store covers 2025-03-19 → latest.
- Checkpoint: a summary table of the market facts (volume per day, trades per day, median size, share of volume in the last 60 and 120 min before gate closure, cross-border share, self-trade share, active agents) with the window and N.

### Phase 2: Microstructure analytics

Each item produces one chart and numbers in `results.json`. In the report, each chart gets a one-sentence **"Trading implication"**.

**A. Term structure.** Volume share, trade count and the standard deviation of price changes (in €/MWh, never log returns, because prices go negative), as a function of **minutes to gate closure**. Show a version by minutes to delivery next to it, to make the point.

**B. Indices.** Gate-closure-relative indices:
- `IDFull`: VWAP of the whole session;
- `ID3_gct`: VWAP over [gate closure − 3h, gate closure];
- `ID1_gct`: VWAP over [gate closure − 1h, gate closure].

Also compute the EPEX-style delivery-relative ID3 and ID1, to show why they break here: in Iberia the last hour before delivery is empty. Then give the distribution of `ID3_gct − DA` by delivery hour and month, its tails, and the share of quarter-hours where |spread| > 20 €/MWh.

**C. Efficiency.**
- For τ ∈ {6h, 3h, 2h, 1h, 30m, 15m} before gate closure, predict `ID1_gct − VWAP_τ` using only information available at τ: recent drift, `DA − VWAP_τ`, volume so far, hour of delivery, and whether a halt lies in between.
- Compare against the martingale forecast (zero), walk-forward by month.
- Report out-of-sample R² and the hit rate, with confidence intervals. Report a null result honestly. A null result is a finding: the edge is not in price history.

**D. Auctions.** Around the IDA2 and IDA3 halts:
- liquidity in the 20 min before and after;
- the price jump across the halt (VWAP over 10 min after minus VWAP over 10 min before);
- continuous VWAP compared with the IDA clearing price;
- whether the convergence is predictable.

**E. Coupling.**
- The distribution of cross-border share per contract (it is bimodal), and a regime classification.
- Net cross-border direction by delivery hour: midday shows imports in the continuous market, night shows exports. Hypothesis: leftover capacity runs against the day-ahead flow.
- Price behaviour by regime: volatility and spread to day-ahead.
- Validate with ENTSO-E cross-border data if a token is available. Otherwise label it a hypothesis.

**F. Concentration.** HHI of agent volume by minutes-to-gate-closure bucket. Aggregate only, no names.

**Acceptance:** `reports/analytics.md` with at most 8 charts, each with a finding-style title, the data window and N in the subtitle, and a trading implication.

### Phase 3: Replay engine and BESS rolling intrinsic (the centrepiece)

**Replay**
- An event-driven clock with step Δ (default 15 min).
- Per-contract market state is built only from trades with `ts < t`.
- Contract lifecycle: opens → trading → halts → gate closure → delivery.

**Mark per contract**
- The VWAP over the last 15 min before t. Fallback: the last trade. If the contract has never traded: the day-ahead price.
- Track how stale each mark is, and never trade on a mark older than `max_mark_age` (a parameter).

**Asset** (`config/assets/bess_default.yaml`, every value printed in the README assumptions table)

| Parameter | Default | Sensitivity |
|---|---|---|
| Power / energy | 10 MW / 20 MWh | 1h, 4h durations |
| Round-trip efficiency | 88%, split as √η per direction | |
| SoC bounds | 5–95% | |
| Initial / terminal SoC | 50% / 50% at the horizon end | |
| Cycles | at most 2 full cycles per delivery day | |
| Degradation cost | 4 €/MWh discharged | 0 and 8 €/MWh |
| Exchange and clearing fee | from OMIE's published tariff, cited; if not found, 0.10 €/MWh per side, flagged as a placeholder | 0 and 0.30 €/MWh |
| Minimum order size | 0.1 | |

**Decision process**

1. **Day-ahead:** the intrinsic schedule against realised day-ahead prices. This is ex-post and price-taking, an optimistic standard benchmark. Label it as such.
2. **Optional IDA legs:** re-optimise against the realised IDA1, IDA2 and IDA3 clearing prices. Also ex-post, also labelled. Run as a variant flag.
3. **Continuous, at every step t:**
   - Solve an LP (HiGHS via `highspy`) over all open quarter-hours, holding the committed positions fixed.
   - In the objective, buy at `mark + c_buy` and sell at `mark − c_sell`, where c is the half-spread estimate plus fees. This stops the optimiser from churning.
   - Constraints: SoC dynamics, power, energy, cycles, terminal SoC.
   - Imbalance slack variables with a penalty large enough that they are used only when the problem is otherwise infeasible.
   - Order the delta only if its expected gain beats costs plus a hysteresis buffer.
   - Fills come from the fill model over (t, t+Δ]. Then update the position and continue.
   - Partial fills create leg risk. The next solve absorbs it.
4. **Settlement:** residual imbalance is settled at a configurable conservative proxy, or at the ESIOS imbalance price if a token is available. Report residual imbalance in MWh; the target is about 0.

**Fill models** (`execution/`)

- **M0, naive.** The full quantity fills at the VWAP of the contract's trades in (t, t+Δ], or at the mark if there were none. Size is unlimited. Label it "what most backtests do".
- **M1, aggressive / taker.** The headline model.
  - Price = `mark ± (half_spread + impact)`.
  - Half-spread: the Roll estimator on the contract's trailing trade-price changes. Fallback: the median |Δp| of trades within 60 s, bucketed by minutes to gate closure.
  - Impact = `κ · σ · sqrt(q / V)`, where V is the contract volume in (t, t+Δ].
  - Filled quantity ≤ π · V, with participation cap π = 10% by default.
  - If V = 0, there is no fill.
- **M2, passive / maker.**
  - Limit price at `mark ∓ half_spread`.
  - Fills only on trades in (t, t+Δ] that print **strictly through** the limit: below it for a buy, above it for a sell.
  - Quantity ≤ π · (volume of those trades), filled at the limit price. Any remainder is cancelled at t+Δ.
- **M3, hybrid.** Passive until the last `N` minutes before gate closure (default 30), then aggressive. This is how desks actually work orders.

**Benchmarks**

| ID | Strategy |
|---|---|
| B0 | Day-ahead only (ex-post intrinsic) |
| B1 | B0 + IDA legs (ex-post) |
| B2 | B0 + continuous rolling intrinsic with M0 |
| B3 | B0 + continuous rolling intrinsic with M1 (**headline, "realistic"**) |
| B4 | B0 + continuous rolling intrinsic with M2 and M3 (variants) |
| B5 | Perfect foresight: a one-shot optimisation against the realised `ID3_gct` per contract, with no costs. Upper bound. |

**Metrics**
- €/MW/year, annualised as P&L / MW × 365 / N_days.
- Capture ratio of B3 against B5.
- Incremental value of the continuous market: B3 − B0.
- **Backtest inflation:** B2 − B3, absolute and in %.
- Cycles per day and energy throughput.
- Monthly P&L.
- Daily P&L distribution: P5, P95, worst day.
- Execution cost paid, in €/MWh traded.
- Fills by minutes-to-gate-closure bucket.
- Residual imbalance.
- Every confidence interval comes from a block bootstrap by delivery day.

**Sensitivities**

| Parameter | Values |
|---|---|
| π | 5, 10, 25% |
| Δ | 5, 15, 60 min |
| Duration | 1h, 2h, 4h |
| Fees | 0, default, 0.30 €/MWh |
| Degradation | 0, 4, 8 €/MWh |

Present them as one compact table or heatmap.

**Mandatory tests**
- **No look-ahead.** For random t, the decision computed from data truncated to `ts < t` is identical to the decision computed from the full data.
- **Accounting identity.** Cash P&L = Σ(sell qty·price) − Σ(buy qty·price) − fees − degradation − imbalance cost. The physical schedule equals the net position. Reconcile every day.
- **Property tests** (hypothesis). SoC stays within bounds, and the cycle limit holds.
- **Fill models.** M2 never fills without a through-print, M1 never exceeds π·V, and M0 ≥ M1 in P&L on the same orders.

**Artefacts**
- A value waterfall chart from B0 through B3, with the inflation bar and B5.
- A sensitivity table.
- `reports/replay_<date>.html`: a plotly replay of one volatile day. For three contracts it shows the trade tape, the mark, the gate-closure line, shaded halts, and the strategy's orders and fills. It also shows the SoC path.

### Phase 4: Participant flow (only possible with OMIE)

**Archetypes**
- First try official unit master data: OMIE agent and unit lists, or the REE/ESIOS programming-unit list with technology. Document the source and how much of the data it covers.
- If that fails or covers too little, cluster agents by behaviour. Features:
  - trades per day and median size;
  - buy share and two-sidedness (share of contracts traded in both directions);
  - inventory turnover;
  - share of volume in the last hour before gate closure;
  - delivery-hour profile, e.g. share in solar hours;
  - cross-border share and self-trade share.
- Use GMM or KMeans, choose k by BIC or silhouette, and check stability with bootstrap re-clustering and the adjusted Rand index.
- Name the clusters by behaviour, for example "two-sided traders", "solar-heavy sellers", "evening buyers", "BESS-like cyclers".
- Foreign counterparties via SIDC form their own group.

**Markouts**
- For each trade and each identified side s (buy = +1, sell = −1): `markout_h = s · (VWAP_contract(t+h ± 2.5 min) − price)`, for h ∈ {5, 15, 30} min.
- If t+h falls after gate closure, use `ID1_gct`.
- Weight by volume and aggregate by archetype × minutes-to-gate-closure bucket. Confidence intervals by day-block bootstrap.

**Liquidity provision**
- Each archetype's share of volume in the last hour before gate closure.
- Whether each archetype is a net buyer or seller, by delivery hour.
- The net position path of the solar-heavy archetype over the day.

**Judgement rule:** public outputs are by archetype only. No firm names, agent codes or unit codes appear in the README, the reports or the charts. Agent-level intermediate data stays under `data/` (gitignored).

**Acceptance:** a markout chart with confidence intervals, plus three findings, each with a trading implication.

### Phase 5: Portability and polish

**Germany (`de_lu.yaml`)**
- timezone Europe/Berlin;
- 60, 30 and 15-minute products, plus blocks;
- intrazonal gate closure 30 min before the start of each product's delivery, and 5 min within a control area;
- cross-zonal gate closure 60 min, as a parameter, since the EU market reform aims for 30;
- continuous trading continues intrazonally during the IDAs, because there are several NEMOs;
- imbalance: reBAP, 15 min.

**Position ledger** at 15-minute resolution. An hourly product equals 4 quarter-hour legs and a 30-minute product equals 2. Test it on a synthetic German fixture with overlapping products, together with the gate-closure logic.

**Adapters**
- A `TradesAdapter` protocol, with an `OmieTradesAdapter` and an `EpexTradesAdapter`.
- The EPEX adapter's field mapping is documented from EPEX's public file specification. It runs on the synthetic fixture only; no proprietary data goes into the repo.

**Optional, only if tokens are in the environment** (never commit tokens)
- `ENTSOE_TOKEN`: day-ahead prices for DE-LU, to compare a day-ahead-only BESS baseline in Spain and Germany.
- `ESIOS_TOKEN`: forecast revisions for solar, wind and load since day-ahead, used to explain `ID3_gct − DA` with a walk-forward regression. This is the "why" behind price moves.

**Docs**
- `README.md`: see Section 5.
- `docs/methodology.md`.
- `docs/desk_memo.md`: one page, five findings. Each finding has the form: finding → trading implication → size with confidence interval → caveat.
- `docs/limitations.md`, written bluntly: no order book; ex-post auction legs; the unit question for `Cantidad`; the cross-border interpretation; the 90-day lag; the fill-model assumptions; the OMIE data terms.
- `docs/porting_to_germany.md`.

## 5. README contract (generated, never hand-typed numbers)

1. **One sentence:** what was built and why it matters to a desk.
2. **Headline scorecard,** generated from `results.json`, with the window, N and 95% confidence intervals:

| Metric | Value | 95% CI |
|---|---|---|
| Continuous volume per day (with unit) | | |
| Share of volume in the last 60 min before gate closure | | |
| Median abs(`ID3_gct` − DA), €/MWh | | |
| BESS value, day-ahead only (B0), k€/MW/yr | | |
| + continuous, naive fills (B2) | | |
| + continuous, realistic fills (B3) | | |
| Perfect-foresight bound (B5) | | |
| Capture ratio B3 / B5 | | |
| Backtest inflation B2 − B3 | | |
| Markout of solar-heavy sellers at +15 min, €/MWh | | |

3. **Three hero charts:** the liquidity and volatility term structure, the BESS value waterfall with the inflation bar, and markouts by archetype.
4. **"Reproduce in three commands"** (`make data`, `make all`, `make report`).
5. A Mermaid architecture diagram.
6. An assumptions table generated from the config.
7. Links to the desk memo, the limitations and the porting note.
8. A note on OMIE's terms of use for publishing derived data. Check those terms.

## 6. Statistical standards

- Confidence intervals come from a block bootstrap by delivery day, because trades within a day are dependent. Use 95%.
- Anything that is fitted is evaluated walk-forward by month. In-sample numbers are never reported as performance.
- Price changes are measured in €/MWh. Never use log returns.
- Every statistic is reported with its N and its window.
- Each chart's title states the finding, its subtitle gives the window and N, and the report adds a one-sentence trading implication.

## 7. Engineering standards

**Stack**
- Python 3.12 with uv.
- Polars (lazy), plus DuckDB where SQL is clearer.
- Parquet via pyarrow.
- pydantic v2 for configuration.
- `highspy` for the LPs.
- typer for the CLI.
- plotly for charts, with kaleido for the static PNGs in the README.
- pytest and hypothesis, ruff, and mypy `--strict` on `src/`.

**Conventions**
- Units go in names: `price_eur_mwh`, `energy_mwh`, `power_mw`, `*_utc`.
- Transforms are pure functions, I/O happens at the edges, and there is no global state.
- Seeds are deterministic.
- Notebooks hold no logic, only plots, and they are optional.

**Performance**
- The full pipeline on 12 months of data must run in about 30 minutes or less on a laptop. Cache intermediate Parquet files.

**Data hygiene**
- Raw data and agent-level data are never committed.
- Read OMIE's terms of use, and record what may be published.
