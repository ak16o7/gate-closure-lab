# Gate Closure Lab

A tick-replay research engine that measures how much value a flexible asset can extract from the Iberian continuous intraday market (SIDC, operated locally by OMIE) after realistic execution, and what trade-level microstructure tells a desk about where that value comes from.

> **Status: Phase 2, microstructure analytics.** OMIE trades and prices are downloaded, parsed into a canonical Parquet store and checked in [reports/qa.md](reports/qa.md). The microstructure analytics (term structure, gate-closure indices, efficiency, auction halts, coupling and concentration) are in [reports/analytics.md](reports/analytics.md), with every figure read from `reports/results.json`. The headline scorecard and assumptions table come with the backtest phases; this README carries no figures until then.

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
