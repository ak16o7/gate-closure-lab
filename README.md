# Gate Closure Lab

A tick-replay research engine that measures how much value a flexible asset can extract from the Iberian continuous intraday market (SIDC, operated locally by OMIE) after realistic execution, and what trade-level microstructure tells a desk about where that value comes from.

> **Status: Phase 3, BESS backtest.** OMIE trades and prices are downloaded, parsed into a canonical Parquet store and checked in [reports/qa.md](reports/qa.md). The microstructure analytics are in [reports/analytics.md](reports/analytics.md). The tick-replay backtest of a 10 MW / 20 MWh battery (day-ahead, auctions, rolling intrinsic in the continuous market under four fill models, perfect foresight) is in [reports/backtest.md](reports/backtest.md), with a replay of one day in `reports/replay_<date>.html`. Every figure is read from `reports/results.json`; the headline scorecard moves into this README with the reporting phase. The assumptions below are rendered from the configuration by `make backtest`.

The thesis: continuous intraday is not a forecasting problem. It is a sequential decision problem with limited liquidity, a hard deadline (gate closure) and an outside option (imbalance settlement). The engine is market-agnostic: German EPEX data plugs in through an adapter.

## Requirements

- [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you)
- GNU make (on Windows: `winget install ezwinports.make`)

## Commands

| Command | What it does | Phase |
|---|---|---|
| `make setup` | `uv sync` and `pre-commit install` | 0 |
| `make check` | ruff, `mypy --strict src`, pytest (offline) | 0 |
| `make data` | download, build the Parquet store, write the QA report | 1 |
| `make analytics` | microstructure analytics | 2 |
| `make backtest` | replay and BESS benchmarks (`BENCH=all`, `SENS=1` for sensitivities) | 3 |
| `make flow` | participant archetypes and markouts | 4 |
| `make report` | charts, `results.json` into README tables and docs | 5 |
| `make all` | data, analytics, backtest, flow, report | |

Stages that belong to a later phase exit with a non-zero code and say which phase builds them.

## Data

All inputs are public OMIE files, fetched by `make data` through one polite downloader: rate-limited, retried with backoff, cached under `data/raw/` and logged with a SHA-256 manifest (settings in `config/sources/omie.yaml`). Only the newest monthly trades archive and incomplete ones are fetched again.

| Dataset | OMIE file | Used for |
|---|---|---|
| Continuous trades | `trades_YYYYMM.zip` | every trade with contract, sides, price, quantity (MW) and match time |
| Continuous price statistics | `precios_pibcic_YYYYMMDD.1` | validation anchor: OMIE's own per-period VWAP, max and min |
| Continuous totals | `pibcic_tot_YYYYMMDD.1` | confirms the unit of `Cantidad` (validation days only) |
| Day-ahead prices | `marginalpdbc_YYYYMMDD.1` | ES and PT day-ahead prices |
| Intraday auction prices | `marginalpibc_YYYYMMDDSS.1` | IDA1-3 prices |

`make data` builds `data/store/`, with trades partitioned by delivery date, and writes [reports/qa.md](reports/qa.md) and `reports/qa_daily.csv`. Every trade gets UTC delivery times, its gate closure from `config/markets/*.yaml`, and flags for cross-border (a hypothesis, see the QA report), ES-PT and same-agent trades. Golden tests reproduce OMIE's published VWAP, maximum and minimum per quarter-hour from the trades on the validation days in `config/data.yaml`; they run whenever the raw files are present and are skipped otherwise.

## Backtest assumptions

Rendered from `config/assets/` and `config/backtest/` by `make backtest`; edit the configuration, not this table.

<!-- backtest-assumptions:begin -->
| Assumption | Value | Config |
|---|---|---|
| Asset | 10 MW / 20 MWh battery (2 h at full power) | `config/assets/bess_default.yaml` |
| Round-trip efficiency | 88%, split as sqrt = 93.8% each way | `config/assets/bess_default.yaml` |
| State of charge | 5% to 95%; starts and ends each day at 50% / 50% | `config/assets/bess_default.yaml` |
| Cycles | at most 2 per day (energy drawn from the cells / capacity) | `config/assets/bess_default.yaml` |
| Degradation | 4 EUR/MWh discharged | `config/assets/bess_default.yaml` |
| Fees | 0.1 EUR/MWh per side, every market (placeholder: OMIE's tariff was not found in a primary source) | `config/assets/bess_default.yaml` |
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
<!-- backtest-assumptions:end -->

## Layout

```
config/            market specs, asset and backtest assumptions (from Phase 1)
src/gateclosure/   ingest, adapters, qa, analytics, replay, execution, strategy, flow, report, cli
tests/             unit and property tests on synthetic fixtures; golden tests on real samples
docs/              SPEC.md and, later, methodology, desk memo, limitations, porting note
data/              raw and derived data (gitignored, never committed)
reports/           generated aggregate outputs: qa.md, results.json
```

## Ground rules

- No look-ahead: a decision at time t sees only trades with `trade_ts_utc < t`.
- UTC everywhere internally; local time only at parsing and in plot labels.
- Units in column names; price changes in €/MWh, never log returns.
- Every published number comes from `reports/results.json`, with its N, its window and, where relevant, a block-bootstrap confidence interval by delivery day.
- Public outputs are aggregated by archetype; no firm names, agent codes or unit codes.
- Tests and CI never touch the network.

The full specification is in [docs/SPEC.md](docs/SPEC.md).

## License and data terms

Code: [MIT](LICENSE).

Data: source OMIE (www.omie.es). OMIE's [legal notice](https://www.omie.es/en/legal-warning) allows free use of the public information on its website provided its original content is fully respected, requires citing the source when the information is used in its original format, and disclaims liability for any use, manipulation or alteration. It grants no redistribution licence. This repository therefore never commits or redistributes raw OMIE files (they stay under the gitignored `data/`) and publishes only aggregated statistics derived from them, citing OMIE as the source. No firm, agent code or unit code appears in any output.
