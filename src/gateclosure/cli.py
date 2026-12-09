"""Command-line entry point: `gateclosure <command>`.

Each command is one stage of the pipeline in docs/SPEC.md section 4. A stage that belongs
to a later phase exits with EXIT_NOT_IMPLEMENTED, so `make` targets fail loudly instead of
pretending to succeed.
"""

import datetime as dt
from pathlib import Path
from typing import Annotated, NoReturn

import typer

from gateclosure import __version__
from gateclosure.adapters.omie import OmieTradesAdapter
from gateclosure.analytics.config import load_analytics_config
from gateclosure.analytics.report import write_report
from gateclosure.analytics.run import run_analytics
from gateclosure.config import DEFAULT_CONFIG_DIR, load_data_config
from gateclosure.ingest.build import build_prices, build_trades
from gateclosure.ingest.downloader import Outcome, PoliteDownloader
from gateclosure.ingest.omie_download import (
    DAILY_DATASETS,
    SAMPLE_DATASETS,
    TRADES,
    download_window,
)
from gateclosure.ingest.sources import load_source
from gateclosure.qa.report import run_qa
from gateclosure.report.results import (
    FIRST_PHASE,
    LAST_PHASE,
    PhaseState,
    Results,
    load_results,
    save_results,
    with_metric,
    with_phase,
)
from gateclosure.spec import load_market_spec, load_venue_specs
from gateclosure.stats.bootstrap import UndefinedStatisticError, load_bootstrap_config

EXIT_NOT_IMPLEMENTED = 3
DEFAULT_RESULTS_PATH = Path("reports/results.json")
QA_METRIC_PREFIXES = ("market.", "qa.")
ANALYTICS_PREFIX = "analytics."
ANALYTICS_TABLES_DIR = "analytics"

ConfigDirOption = Annotated[
    Path, typer.Option(help="Configuration directory.", file_okay=False, exists=True)
]

app = typer.Typer(
    name="gateclosure",
    help="Gate Closure Lab: tick-replay research on continuous intraday power markets.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"gateclosure {__version__}")
        raise typer.Exit


@app.callback()
def _root(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_print_version, is_eager=True, help="Print the version and exit."
        ),
    ] = False,
) -> None:
    """Gate Closure Lab: tick-replay research on continuous intraday power markets."""


def _not_implemented(command: str, phase: int) -> NoReturn:
    typer.echo(
        f"'{command}' is not implemented yet: it is built in Phase {phase} (docs/SPEC.md, sec. 4).",
        err=True,
    )
    raise typer.Exit(code=EXIT_NOT_IMPLEMENTED)


@app.command()
def download(
    datasets: Annotated[
        list[str] | None,
        typer.Option("--dataset", help="Limit to these datasets (repeatable)."),
    ] = None,
    end: Annotated[
        dt.datetime | None,
        typer.Option(formats=["%Y-%m-%d"], help="Last delivery date of daily files."),
    ] = None,
    config_dir: ConfigDirOption = DEFAULT_CONFIG_DIR,
) -> None:
    """Fetch OMIE files into data/raw/ through the polite, cached downloader."""
    data_cfg = load_data_config(config_dir)
    source = load_source("omie", config_dir)
    with PoliteDownloader(source, data_cfg.raw_dir) as downloader:
        summary = download_window(
            downloader,
            source,
            start=data_cfg.store_start,
            today=dt.datetime.now(dt.UTC).date(),
            end=end.date() if end else None,
            datasets=datasets or (TRADES, *DAILY_DATASETS, *SAMPLE_DATASETS),
            sample_days=data_cfg.validation_days,
            log=typer.echo,
        )
    counts = ", ".join(f"{o.value}={summary.count(o)}" for o in Outcome)
    typer.echo(f"latest trades session: {summary.latest_session}; {counts}")
    if summary.count(Outcome.FAILED):
        raise typer.Exit(code=1)


@app.command()
def build(config_dir: ConfigDirOption = DEFAULT_CONFIG_DIR) -> None:
    """Parse raw files into the canonical Parquet store, partitioned by delivery date."""
    data_cfg = load_data_config(config_dir)
    source = load_source("omie", config_dir)
    specs = load_venue_specs("OMIE", config_dir)
    adapter = OmieTradesAdapter(specs, quantity_unit=source.trades_quantity_unit)
    summary = build_trades(
        data_cfg.raw_dir, data_cfg.store_dir, adapter, start=data_cfg.store_start, log=typer.echo
    )
    typer.echo(f"sessions built: {summary.sessions_built}, unchanged: {summary.sessions_skipped}")
    tables = build_prices(data_cfg.raw_dir, data_cfg.store_dir, specs, start=data_cfg.store_start)
    for name, rows in tables.items():
        typer.echo(f"{name}: {rows} rows")


@app.command()
def qa(
    config_dir: ConfigDirOption = DEFAULT_CONFIG_DIR,
    reports_dir: Annotated[Path, typer.Option(help="Output directory.", file_okay=False)] = Path(
        "reports"
    ),
) -> None:
    """Run the data-quality checks, write reports/qa.md and the market facts to results.json."""
    data_cfg = load_data_config(config_dir)
    today = dt.datetime.now(dt.UTC).date()
    result = run_qa(
        data_cfg.store_dir,
        load_venue_specs("OMIE", config_dir),
        start=data_cfg.store_start,
        bootstrap_config=load_bootstrap_config(config_dir),
        generated_on=today,
    )
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "qa.md").write_bytes(result.markdown.encode("utf-8"))
    daily_csv = reports_dir / "qa_daily.csv"
    with daily_csv.open("wb") as handle:
        result.daily.write_csv(handle, float_precision=4)
    results_path = reports_dir / "results.json"
    previous = load_results(results_path)
    # Replace every QA metric so a renamed or dropped statistic cannot linger.
    kept = {k: m for k, m in previous.metrics.items() if not k.startswith(QA_METRIC_PREFIXES)}
    results = Results(phases=dict(previous.phases), metrics=kept)
    for key, metric in sorted(result.metrics.items()):
        results = with_metric(results, key, metric)
    save_results(results, results_path)
    typer.echo(f"wrote {reports_dir / 'qa.md'}, {daily_csv}, {len(result.metrics)} metrics")


@app.command()
def analytics(
    config_dir: ConfigDirOption = DEFAULT_CONFIG_DIR,
    reports_dir: Annotated[Path, typer.Option(help="Output directory.", file_okay=False)] = Path(
        "reports"
    ),
    images: Annotated[
        bool, typer.Option("--images/--no-images", help="Render the PNG charts (needs a browser).")
    ] = True,
) -> None:
    """Compute the microstructure analytics and write reports/analytics.md."""
    data_cfg = load_data_config(config_dir)
    cfg = load_analytics_config(config_dir)
    spec = load_market_spec(cfg.reference_zone, config_dir)
    try:
        run = run_analytics(
            data_cfg.store_dir,
            data_cfg.store_start,
            spec,
            cfg,
            load_bootstrap_config(config_dir),
            log=typer.echo,
        )
    except UndefinedStatisticError as error:
        typer.echo(f"analytics: not enough data in the store. {error}", err=True)
        raise typer.Exit(code=1) from error
    tables_dir = reports_dir / ANALYTICS_TABLES_DIR
    tables_dir.mkdir(parents=True, exist_ok=True)
    for name, table in sorted(run.summary.tables.items()):
        with (tables_dir / f"{name}.csv").open("wb") as handle:
            table.write_csv(handle, float_precision=4)
    results_path = reports_dir / "results.json"
    previous = load_results(results_path)
    # Replace every analytics metric so a renamed or dropped statistic cannot linger.
    kept = {k: m for k, m in previous.metrics.items() if not k.startswith(ANALYTICS_PREFIX)}
    results = Results(phases=dict(previous.phases), metrics=kept)
    for key, metric in sorted(run.summary.metrics.items()):
        results = with_metric(results, key, metric)
    save_results(results, results_path)
    chart_list = write_report(
        results,
        run.summary.tables,
        cfg,
        spec,
        reports_dir,
        excluded=run.excluded,
        generated_on=dt.datetime.now(dt.UTC).date(),
        render_images=images,
    )
    typer.echo(
        f"wrote {reports_dir / 'analytics.md'} ({len(chart_list)} charts), "
        f"{len(run.summary.tables)} tables, {len(run.summary.metrics)} metrics"
    )


@app.command()
def backtest(
    bench: Annotated[str, typer.Option(help="Benchmark id (B0..B5) or 'all'.")] = "B3",
    sensitivities: Annotated[
        bool,
        typer.Option("--sensitivities/--no-sensitivities", help="Also run the sensitivity grid."),
    ] = False,
) -> None:
    """Replay the continuous market and run the BESS benchmarks."""
    _not_implemented("backtest", 3)


@app.command()
def flow() -> None:
    """Build participant archetypes, markouts and liquidity-provision outputs."""
    _not_implemented("flow", 4)


@app.command()
def report() -> None:
    """Render charts and inject results.json figures into the README and docs."""
    _not_implemented("report", 5)


@app.command("record-phase")
def record_phase(
    phase: Annotated[int, typer.Argument(min=FIRST_PHASE, max=LAST_PHASE, help="Phase number.")],
    status: Annotated[PhaseState, typer.Argument(help="New status of the phase.")],
    note: Annotated[str, typer.Option(help="Short note stored with the status.")] = "",
    results_path: Annotated[
        Path, typer.Option(help="Path of results.json.", dir_okay=False)
    ] = DEFAULT_RESULTS_PATH,
) -> None:
    """Record a phase's status in reports/results.json."""
    today = dt.datetime.now(dt.UTC).date()
    updated = with_phase(
        load_results(results_path), phase=phase, status=status, on=today, note=note
    )
    save_results(updated, results_path)
    typer.echo(f"phase {phase}: {status.value} ({today.isoformat()}) -> {results_path}")


def main() -> None:
    app()
