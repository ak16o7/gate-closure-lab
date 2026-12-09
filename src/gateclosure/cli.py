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
from gateclosure.report.results import (
    FIRST_PHASE,
    LAST_PHASE,
    PhaseState,
    load_results,
    save_results,
    with_phase,
)

EXIT_NOT_IMPLEMENTED = 3
DEFAULT_RESULTS_PATH = Path("reports/results.json")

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
def download() -> None:
    """Fetch OMIE files into data/raw/ through the polite, cached downloader."""
    _not_implemented("download", 1)


@app.command()
def build() -> None:
    """Parse raw files into the canonical Parquet store, partitioned by delivery date."""
    _not_implemented("build", 1)


@app.command()
def qa() -> None:
    """Run the data-quality checks and write reports/qa.md."""
    _not_implemented("qa", 1)


@app.command()
def analytics() -> None:
    """Compute the microstructure analytics and write reports/analytics.md."""
    _not_implemented("analytics", 2)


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
