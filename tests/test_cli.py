"""CLI skeleton: every pipeline stage exists and later-phase stages fail loudly."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from gateclosure import __version__
from gateclosure.cli import EXIT_NOT_IMPLEMENTED, app

runner = CliRunner()

PIPELINE_COMMANDS = ("download", "build", "qa", "analytics", "backtest", "flow", "report")
UNBUILT_STAGES = {
    "analytics": 2,
    "backtest": 3,
    "flow": 4,
    "report": 5,
}


def test_help_lists_every_pipeline_command() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in [*PIPELINE_COMMANDS, "record-phase"]:
        assert command in result.output


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


@pytest.mark.parametrize(("command", "phase"), UNBUILT_STAGES.items())
def test_unbuilt_stages_exit_non_zero_and_name_their_phase(command: str, phase: int) -> None:
    result = runner.invoke(app, [command])
    assert result.exit_code == EXIT_NOT_IMPLEMENTED
    assert f"Phase {phase}" in result.output


def test_backtest_accepts_the_make_flags() -> None:
    result = runner.invoke(app, ["backtest", "--bench", "all", "--sensitivities"])
    assert result.exit_code == EXIT_NOT_IMPLEMENTED


def test_record_phase_writes_results_json(tmp_path: Path) -> None:
    path = tmp_path / "results.json"
    result = runner.invoke(
        app, ["record-phase", "0", "complete", "--note", "scaffold", "--results-path", str(path)]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["phases"]["0"]["status"] == "complete"
    assert payload["phases"]["0"]["note"] == "scaffold"


def test_record_phase_rejects_an_unknown_phase(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["record-phase", "9", "complete", "--results-path", str(tmp_path / "r.json")]
    )
    assert result.exit_code != 0
    assert not (tmp_path / "r.json").exists()
