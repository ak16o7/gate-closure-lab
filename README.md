# Gate Closure Lab

A tick-replay research engine that measures how much value a flexible asset can extract from the Iberian continuous intraday market (SIDC, operated locally by OMIE) after realistic execution, and what trade-level microstructure tells a desk about where that value comes from.

> **Status: Phase 0, scaffold.** No data has been processed yet. The headline scorecard, charts and assumptions table are generated from `reports/results.json` and the configs in later phases; this README carries no figures until then.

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

## License

[MIT](LICENSE). OMIE's terms of use for derived data are reviewed in Phase 1 and summarised here before any derived data is published.
