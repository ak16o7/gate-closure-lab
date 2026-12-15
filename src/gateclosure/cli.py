"""Command-line entry point: `gateclosure <command>`.

Each command is one stage of the pipeline in docs/SPEC.md section 4. A stage that cannot
run on the data it finds exits non-zero, so `make` targets fail loudly instead of
pretending to succeed.
"""

import datetime as dt
import os
from pathlib import Path
from typing import Annotated

import typer

from gateclosure import __version__
from gateclosure.adapters.omie import OmieTradesAdapter
from gateclosure.analytics.config import load_analytics_config
from gateclosure.analytics.report import write_report
from gateclosure.analytics.run import run_analytics
from gateclosure.config import DEFAULT_CONFIG_DIR, load_data_config
from gateclosure.envfile import load_env_file
from gateclosure.flow import report as flow_report
from gateclosure.flow.config import load_flow_config
from gateclosure.flow.disclosure import DisclosureError
from gateclosure.flow.run import run_flow
from gateclosure.ingest.build import build_prices, build_trades
from gateclosure.ingest.downloader import Downloader, Outcome
from gateclosure.ingest.esios import (
    build_esios,
    download_indicators,
    esios_headers,
    has_token,
    load_esios_spec,
)
from gateclosure.ingest.omie_download import (
    DAILY_DATASETS,
    SAMPLE_DATASETS,
    SNAPSHOT_DATASETS,
    TRADES,
    download_window,
)
from gateclosure.ingest.sources import load_source
from gateclosure.qa.published import load_qa_references
from gateclosure.qa.report import run_qa
from gateclosure.report import pages
from gateclosure.report.replay import write_replay
from gateclosure.report.results import (
    FIRST_PHASE,
    LAST_PHASE,
    Metric,
    PhaseState,
    Results,
    Window,
    load_results,
    save_results,
    with_metric,
    with_phase,
)
from gateclosure.spec import load_market_spec, load_venue_specs
from gateclosure.stats.bootstrap import UndefinedStatisticError, load_bootstrap_config
from gateclosure.store import complete_delivery_dates
from gateclosure.strategy import report as backtest_report
from gateclosure.strategy.config import load_asset_config, load_backtest_config
from gateclosure.strategy.run import most_divergent_day, replay_day, run_backtest
from gateclosure.strategy.runner import select_benchmarks

DEFAULT_RESULTS_PATH = Path("reports/results.json")
QA_METRIC_PREFIXES = ("market.", "qa.")
ANALYTICS_PREFIX = "analytics."
ANALYTICS_TABLES_DIR = "analytics"
BACKTEST_PREFIX = "backtest."
FLOW_PREFIX = "flow."
REPLAY_METRIC = "backtest.replay.mean_abs_id3_minus_da_eur_mwh"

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
    load_env_file()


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
    """Fetch OMIE files into data/raw/ through the rate-limited, cached downloader."""
    data_cfg = load_data_config(config_dir)
    source = load_source("omie", config_dir)
    with Downloader(source, data_cfg.raw_dir) as downloader:
        summary = download_window(
            downloader,
            source,
            start=data_cfg.store_start,
            today=dt.datetime.now(dt.UTC).date(),
            end=end.date() if end else None,
            datasets=datasets or (TRADES, *DAILY_DATASETS, *SAMPLE_DATASETS, *SNAPSHOT_DATASETS),
            sample_days=data_cfg.validation_days,
            log=typer.echo,
        )
    counts = ", ".join(f"{o.value}={summary.count(o)}" for o in Outcome)
    typer.echo(f"latest trades session: {summary.latest_session}, {counts}")
    if summary.count(Outcome.FAILED):
        raise typer.Exit(code=1)


@app.command()
def esios(
    end: Annotated[
        dt.datetime | None,
        typer.Option(formats=["%Y-%m-%d"], help="Last day to fetch (default: last delivery)."),
    ] = None,
    config_dir: ConfigDirOption = DEFAULT_CONFIG_DIR,
) -> None:
    """Fetch REE e·sios indicators (needs ESIOS_TOKEN) and add them to the store."""
    data_cfg = load_data_config(config_dir)
    spec = load_esios_spec(config_dir)
    if not has_token(spec):
        typer.echo(f"{spec.token_env} not set (environment or .env): skipping e·sios")
        return
    last = end.date() if end else _last_delivery(data_cfg.store_dir, data_cfg.store_start)
    with Downloader(spec, data_cfg.raw_dir, headers=esios_headers(spec)) as downloader:
        summary = download_indicators(downloader, spec, data_cfg.store_start, last, log=typer.echo)
    counts = ", ".join(f"{o.value}={summary.count(o)}" for o in Outcome)
    typer.echo(f"e·sios to {last}: {counts}")
    table = build_esios(data_cfg.raw_dir, data_cfg.store_dir, spec)
    typer.echo(f"wrote {table.height:,} e·sios values")
    if summary.count(Outcome.FAILED):
        raise typer.Exit(code=1)


def _last_delivery(store_dir: Path, start: dt.date) -> dt.date:
    days = complete_delivery_dates(store_dir, start=start)
    return days[-1] if days else dt.datetime.now(dt.UTC).date()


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
        references=load_qa_references(config_dir),
        esios_spec=load_esios_spec(config_dir),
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
    bench: Annotated[str, typer.Option(help="Benchmark id (B0..B5, B4) or 'all'.")] = "B3",
    sensitivities: Annotated[
        bool,
        typer.Option("--sensitivities/--no-sensitivities", help="Also run the sensitivity grid."),
    ] = False,
    config_dir: ConfigDirOption = DEFAULT_CONFIG_DIR,
    reports_dir: Annotated[Path, typer.Option(help="Output directory.", file_okay=False)] = Path(
        "reports"
    ),
    readme: Annotated[
        Path, typer.Option(help="README that receives the assumptions table.", dir_okay=False)
    ] = Path("README.md"),
    images: Annotated[
        bool, typer.Option("--images/--no-images", help="Render the PNG charts (needs a browser).")
    ] = True,
    workers: Annotated[int, typer.Option(help="Worker processes, 0 uses one per CPU.", min=0)] = 0,
) -> None:
    """Replay the continuous market and run the BESS benchmarks. Write reports/backtest.md."""
    try:
        chosen = select_benchmarks(bench)
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="--bench") from error
    data_cfg = load_data_config(config_dir)
    cfg = load_backtest_config(config_dir)
    asset = load_asset_config(config_dir, cfg.asset)
    spec = load_market_spec(cfg.reference_zone, config_dir)
    id_cfg = load_analytics_config(config_dir).indices
    try:
        run = run_backtest(
            data_cfg.store_dir,
            data_cfg.backtest_start,
            spec,
            cfg,
            asset,
            id_cfg,
            load_bootstrap_config(config_dir),
            chosen=chosen,
            sensitivities=sensitivities,
            workers=workers or (os.cpu_count() or 1),
            log=typer.echo,
        )
    except (UndefinedStatisticError, ValueError) as error:
        typer.echo(f"backtest: not enough data in the store. {error}", err=True)
        raise typer.Exit(code=1) from error
    tables_dir = reports_dir / backtest_report.TABLES_DIR
    tables_dir.mkdir(parents=True, exist_ok=True)
    for name, frame in sorted(run.summary.tables.items()):
        with (tables_dir / f"{name}.csv").open("wb") as handle:
            frame.write_csv(handle, float_precision=4)
    results_path = reports_dir / "results.json"
    previous = load_results(results_path)
    # Replace every backtest metric so a renamed or dropped statistic cannot linger.
    kept = {k: m for k, m in previous.metrics.items() if not k.startswith(BACKTEST_PREFIX)}
    results = Results(phases=dict(previous.phases), metrics=kept)
    for key, metric in sorted(run.summary.metrics.items()):
        results = with_metric(results, key, metric)
    replay_file = None
    if "B3" in chosen and run.divergence:
        day = most_divergent_day(run.divergence)
        results = with_metric(
            results,
            REPLAY_METRIC,
            Metric(
                value=run.divergence[day],
                unit="EUR/MWh",
                n=1,
                n_counts="delivery days",
                window=Window(start=day, end=day),
                note="Mean |ID3_gct - day-ahead| on the replayed day, the largest in the window.",
            ),
        )
        replayed = replay_day(data_cfg.store_dir, spec, cfg, asset, id_cfg, day)
        replay_file = write_replay(replayed, spec.tz, run.divergence[day], reports_dir).name
    save_results(results, results_path)
    figures = backtest_report.write_report(
        results,
        run.summary.tables,
        asset,
        cfg,
        reports_dir,
        benches=run.benchmarks,
        skipped=run.skipped,
        excluded=run.excluded,
        missing_auctions=run.auctions_without_prices,
        replay_file=replay_file,
        generated_on=dt.datetime.now(dt.UTC).date(),
        render_images=images,
    )
    text = readme.read_text(encoding="utf-8")
    block = backtest_report.assumptions_table(asset, cfg)
    readme.write_bytes(backtest_report.inject_readme(text, block).encode("utf-8"))
    typer.echo(
        f"wrote {reports_dir / 'backtest.md'} ({len(figures)} charts), "
        f"{len(run.summary.tables)} tables, {len(run.summary.metrics)} metrics, "
        f"{len(run.days)} days. Replay: {replay_file or 'none'}"
    )


@app.command()
def flow(
    config_dir: ConfigDirOption = DEFAULT_CONFIG_DIR,
    reports_dir: Annotated[Path, typer.Option(help="Output directory.", file_okay=False)] = Path(
        "reports"
    ),
    images: Annotated[
        bool, typer.Option("--images/--no-images", help="Render the PNG charts (needs a browser).")
    ] = True,
    workers: Annotated[int, typer.Option(help="Worker processes, 0 uses one per CPU.", min=0)] = 0,
) -> None:
    """Build participant archetypes, markouts and liquidity provision. Write reports/flow.md."""
    data_cfg = load_data_config(config_dir)
    cfg = load_flow_config(config_dir)
    spec = load_market_spec(cfg.reference_zone, config_dir)
    try:
        run = run_flow(
            data_cfg.store_dir,
            data_cfg.raw_dir,
            data_cfg.store_start,
            spec,
            cfg,
            load_analytics_config(config_dir).indices,
            load_bootstrap_config(config_dir),
            workers=workers or (os.cpu_count() or 1),
            log=typer.echo,
        )
    except FileNotFoundError as error:
        typer.echo(f"flow: {error}", err=True)
        raise typer.Exit(code=1) from error
    except (UndefinedStatisticError, ValueError, DisclosureError) as error:
        typer.echo(f"flow: cannot publish. {error}", err=True)
        raise typer.Exit(code=1) from error
    results_path = reports_dir / "results.json"
    previous = load_results(results_path)
    # Replace every flow metric so a renamed or dropped statistic cannot linger.
    kept = {k: m for k, m in previous.metrics.items() if not k.startswith(FLOW_PREFIX)}
    results = Results(phases=dict(previous.phases), metrics=kept)
    for key, metric in sorted(run.summary.metrics.items()):
        results = with_metric(results, key, metric)
    save_results(results, results_path)
    figures = flow_report.write_report(
        run.summary,
        cfg,
        run.register,
        reports_dir,
        generated_on=dt.datetime.now(dt.UTC).date(),
        render_images=images,
    )
    typer.echo(
        f"wrote {reports_dir / 'flow.md'} ({len(figures)} charts), "
        f"{len(run.summary.tables)} tables, {len(run.summary.metrics)} metrics, "
        f"{len(run.days)} days, {len(run.summary.archetypes)} archetypes"
    )


@app.command()
def report(
    config_dir: ConfigDirOption = DEFAULT_CONFIG_DIR,
    reports_dir: Annotated[
        Path, typer.Option(help="Directory with results.json and figures.", file_okay=False)
    ] = Path("reports"),
    root: Annotated[
        Path,
        typer.Option(help="Repository root that receives README.md and docs/.", file_okay=False),
    ] = Path(),
    images: Annotated[
        bool,
        typer.Option(
            "--images/--no-images",
            help="Render the README charts to PNG (needs a Chromium browser).",
        ),
    ] = False,
) -> None:
    """Write README.md and docs/*.md from reports/results.json and config."""
    ctx = pages.load_context(config_dir, reports_dir)
    if images:
        charts_cfg = ctx.backtest.report.charts
        rendered = pages.render_readme_pngs(
            ctx, width=charts_cfg.width_px, height=charts_cfg.height_px, scale=charts_cfg.scale
        )
        typer.echo(f"rendered {len(rendered)} README charts to PNG")
        ctx = pages.load_context(config_dir, reports_dir)
    try:
        written = pages.write_pages(ctx, root)
    except pages.MissingMetricError as error:
        typer.echo(
            f"report: results.json lacks {error}. Run the phase that produces it first.", err=True
        )
        raise typer.Exit(code=1) from error
    typer.echo("wrote " + ", ".join(str(p) for p in written))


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
