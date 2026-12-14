# Gate Closure Lab. Recipes call only `uv`, so they run under sh (Linux/macOS, CI) and
# cmd.exe (GNU make on Windows) alike.

UV ?= uv
RUN := $(UV) run
CLI := $(RUN) gateclosure
LINT_PATHS := src tests scripts

# make backtest BENCH=all SENS=1
BENCH ?= B3
SENS ?=

.DEFAULT_GOAL := help
.PHONY: help setup check lint typecheck test format data analytics backtest flow report all

help:
	@echo "setup      uv sync + pre-commit install"
	@echo "check      ruff + mypy --strict src + pytest (offline)"
	@echo "format     apply ruff formatting and safe fixes"
	@echo "data       download + build parquet store + QA report"
	@echo "analytics  Phase 2 outputs"
	@echo "backtest   Phase 3 outputs (BENCH=all, SENS=1 for sensitivities)"
	@echo "flow       Phase 4 outputs"
	@echo "report     charts, results.json -> README tables, docs"
	@echo "all        data -> analytics -> backtest -> flow -> report"

setup:
	$(UV) sync
	$(RUN) pre-commit install

check: lint typecheck test

lint:
	$(RUN) ruff check $(LINT_PATHS)
	$(RUN) ruff format --check $(LINT_PATHS)

typecheck:
	$(RUN) mypy --strict src

test:
	$(RUN) pytest

format:
	$(RUN) ruff format $(LINT_PATHS)
	$(RUN) ruff check --fix $(LINT_PATHS)

data:
	$(CLI) download
	$(CLI) build
	$(CLI) esios
	$(CLI) qa

analytics:
	$(CLI) analytics

backtest:
	$(CLI) backtest --bench $(BENCH) $(if $(SENS),--sensitivities,--no-sensitivities)

flow:
	$(CLI) flow

report:
	$(CLI) report $(if $(IMAGES),--images,)

# Target-specific values propagate to prerequisites: the full run backtests every benchmark
# and every sensitivity, as the published results do.
all: BENCH := all
all: SENS := 1
all: data analytics backtest flow report
