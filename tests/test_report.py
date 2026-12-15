"""Phase 5 report: README and docs come from results.json and config, never by hand."""

import dataclasses
import re
import shutil
from pathlib import Path

import plotly.graph_objects as go
import pytest
from typer.testing import CliRunner

from gateclosure.cli import app
from gateclosure.report import charts, pages
from gateclosure.report.results import ConfidenceInterval, Results, save_results
from gateclosure.strategy import report as backtest_report

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
REPORTS = ROOT / "reports"
LINK = re.compile(r"\]\(([^)\s]+)\)")


@pytest.fixture(scope="module")
def ctx() -> pages.PageContext:
    return pages.load_context(CONFIG, REPORTS)


def test_committed_pages_are_generated_from_committed_results(ctx: pages.PageContext) -> None:
    for rel, text in pages.render_all(ctx).items():
        committed = (ROOT / rel).read_text(encoding="utf-8")
        assert committed == text, f"{rel} differs from `gateclosure report`. Rerun make report"


def test_scorecard_has_every_row_of_the_readme_contract(ctx: pages.PageContext) -> None:
    readme = pages.readme(ctx)
    rows = [line for line in readme.splitlines() if line.startswith("| ")]
    labels = [label for label, _, _ in pages.scorecard_rows(ctx)]
    extra = len(pages.execution_rows(ctx)) + len(pages.esios_rows(ctx))
    assert len(labels) == 10 + extra  # SPEC's ten, then execution and e·sios rows
    for label in labels:
        assert any(row.startswith(f"| {label} |") for row in rows), label
    assert "```mermaid" in readme
    for command in ("make data", "make all", "make report"):
        assert command in readme


def test_readme_keeps_the_markers_the_backtest_writes_into(ctx: pages.PageContext) -> None:
    readme = pages.readme(ctx)
    block = backtest_report.assumptions_table(ctx.asset, ctx.backtest)
    assert backtest_report.inject_readme(readme, block) == readme


def test_every_relative_link_resolves(ctx: pages.PageContext) -> None:
    for rel, text in pages.render_all(ctx).items():
        base = (ROOT / rel).parent
        for target in LINK.findall(text):
            if target.startswith(("http://", "https://", "#", "<")):
                continue
            path = (base / target.split("#")[0]).resolve()
            assert path.exists(), f"{rel} links to missing {target}"


def test_a_missing_metric_stops_the_report(ctx: pages.PageContext) -> None:
    metrics = dict(ctx.results.metrics)
    del metrics["backtest.b3.eur_per_mw_year"]
    broken = dataclasses.replace(ctx, results=Results(phases=ctx.results.phases, metrics=metrics))
    with pytest.raises(pages.MissingMetricError, match=r"backtest\.b3\.eur_per_mw_year"):
        pages.render_all(broken)


def _with_interval(ctx: pages.PageContext, key: str, low: float, high: float) -> pages.PageContext:
    metric = ctx.results.metrics[key]
    assert metric.ci is not None
    ci = ConfidenceInterval(
        low=low, high=high, n_resamples=metric.ci.n_resamples, seed=metric.ci.seed
    )
    metrics = dict(ctx.results.metrics) | {
        key: metric.model_copy(update={"value": (low + high) / 2, "ci": ci})
    }
    return dataclasses.replace(ctx, results=Results(phases=ctx.results.phases, metrics=metrics))


def test_wording_follows_the_interval_not_the_point_estimate(ctx: pages.PageContext) -> None:
    flat = _with_interval(ctx, "backtest.inflation_b2_minus_b3_eur_per_mw_year", -1000.0, 1000.0)
    assert "naive fills report no measurably different value" in pages.readme(flat)
    assert "Fill models do not move" in pages.desk_memo(flat)
    none = _with_interval(ctx, "backtest.uplift_b3_minus_b0_eur_per_mw_year", -500.0, 900.0)
    assert "adds nothing measurable" in pages.desk_memo(none)


def test_report_command_writes_readme_and_docs(tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    shutil.copytree(REPORTS / "figures", reports / "figures")
    shutil.copy(REPORTS / "results.json", reports / "results.json")
    for name in ("qa.md", "analytics.md", "backtest.md", "flow.md"):
        shutil.copy(REPORTS / name, reports / name)
    outcome = CliRunner().invoke(
        app,
        [
            "report",
            "--config-dir",
            str(CONFIG),
            "--reports-dir",
            str(reports),
            "--root",
            str(tmp_path),
        ],
    )
    assert outcome.exit_code == 0, outcome.output
    assert (tmp_path / "README.md").read_text(encoding="utf-8") == (ROOT / "README.md").read_text(
        encoding="utf-8"
    )
    for name in pages.DOCS:
        assert (tmp_path / "docs" / name).exists()


def test_report_command_fails_on_missing_metrics(tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    save_results(Results(), reports / "results.json")
    outcome = CliRunner().invoke(
        app,
        [
            "report",
            "--config-dir",
            str(CONFIG),
            "--reports-dir",
            str(reports),
            "--root",
            str(tmp_path),
        ],
    )
    assert outcome.exit_code == 1
    assert "results.json lacks" in outcome.output
    assert not (tmp_path / "README.md").exists()


def test_figures_read_back_from_their_html_page(tmp_path: Path) -> None:
    fig = go.Figure(go.Scatter(x=[1, 2, 3], y=[4.5, -1.25, 0.0], name="series"))
    page = charts.save_html(fig, tmp_path / "f.html", title="T", subtitle="S", div_id="f")
    back = charts.figure_from_html(page)
    assert list(back.data[0].x) == [1, 2, 3]
    assert list(back.data[0].y) == [4.5, -1.25, 0.0]
    assert back.data[0].name == "series"


def test_readme_cites_the_sequential_decision_framing(ctx: pages.PageContext) -> None:
    readme = pages.readme(ctx)
    assert f"sequential decision problem ([Boukas et al., 2021]({pages.BOUKAS_2021_DOI}))" in readme
    references = readme.split("## References", 1)[1].split("\n## ", 1)[0]
    assert "*Machine Learning*, 110(9), 2335-2387" in references
    assert pages.BOUKAS_2021_DOI in references
