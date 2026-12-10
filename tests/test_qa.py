"""End-to-end QA on a synthetic two-day store: raw files -> store -> checks -> report."""

import datetime as dt
import json
import shutil
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from gateclosure.cli import app
from gateclosure.qa import checks
from gateclosure.qa.published import PublishedZoneVolume, zone_volumes
from gateclosure.qa.report import QaResult, run_qa
from gateclosure.spec import load_venue_specs
from gateclosure.stats.bootstrap import BootstrapConfig
from gateclosure.store import scan_trades
from synthetic_store import CONFIG, DAYS, START, build_store


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_store(tmp_path_factory.mktemp("qa"))


@pytest.fixture(scope="module")
def qa_result(store: Path) -> QaResult:
    return run_qa(
        store,
        load_venue_specs("OMIE", CONFIG),
        start=START,
        bootstrap_config=BootstrapConfig(n_resamples=200, level=0.95, seed=3),
        generated_on=dt.date(2026, 12, 9),
    )


def test_market_facts_are_day_block_bootstrapped_with_n_and_window(qa_result: QaResult) -> None:
    m = qa_result.metrics
    volume = m["market.volume_per_day"]
    assert volume.value == pytest.approx(((2 + 1 + 3) / 4 + (5 + 1 + 0.5) / 4) / 2)
    assert (volume.n, volume.n_counts) == (2, "delivery days")
    assert (volume.window.start, volume.window.end) == DAYS
    assert volume.ci is not None
    assert volume.ci.method == "block_bootstrap_by_delivery_day"
    assert m["market.trades_per_day"].value == 3.0
    total = (2 + 1 + 3 + 5 + 1 + 0.5) / 4
    assert m["market.share_volume_last_60min_before_gct"].value == pytest.approx(0.5 / total)
    assert m["market.share_volume_last_120min_before_gct"].value == pytest.approx(0.625 / total)
    assert m["market.cross_border_share_volume"].value == pytest.approx(0.5 / total)
    assert m["market.self_trade_share_trades"].value == pytest.approx(1 / 6)
    assert m["market.median_trade_size"].value == 1.0
    assert m["market.active_agents_in_window"].value == 3.0
    assert m["qa.trades_after_gate_closure"].value == 0.0


def test_report_shows_integrity_reconciliation_and_unit_evidence(qa_result: QaResult) -> None:
    md = qa_result.markdown
    assert "| **Trades after gate closure (must be 0)** | 0 |" in md
    assert md.endswith("\n")
    assert not md.endswith("\n\n")
    assert "`Cantidad` is MW, confirmed" in md
    for code in ("AGA", "AGB", "AGC", "AGAU01"):
        assert code not in md, "agent or unit codes leaked into the report"
    reproduced = qa_result.metrics["qa.reconciliation_es_share_periods_reproduced"]
    assert (reproduced.value, reproduced.n) == (1.0, 4)
    assert qa_result.metrics["qa.reconciliation_es_failing_days"].value == 0.0
    # No synthetic trade has a PT leg, so there is nothing to reconcile for PT.
    assert "qa.reconciliation_pt_share_periods_reproduced" not in qa_result.metrics


def test_reconciliation_and_column_order_checks(store: Path) -> None:
    trades = scan_trades(store, start=START)
    cont = pl.read_parquet(store / "continuous_prices.parquet")
    es, failures = checks.reconcile_published(trades, cont, "ES")
    assert es["traded_periods"] == 4
    assert es["max_abs_vwap_diff"] <= checks.VWAP_TOLERANCE_EUR_MWH
    assert es["failing_periods"] == es["untraded_published_nonzero"] == 0
    assert failures.is_empty()

    # A trade that OMIE's statistics leave out shows up as a maximum above the published one.
    tampered = cont.with_columns(
        pl.when(pl.col("max_es_eur_mwh") == 60.0)
        .then(55.0)
        .otherwise(pl.col("max_es_eur_mwh"))
        .alias("max_es_eur_mwh")
    )
    es, failures = checks.reconcile_published(trades, tampered, "ES")
    assert es["failing_periods"] == 1
    assert failures.select(
        "delivery_date", "high_above_published", "low_below_published"
    ).rows() == [(DAYS[0], 1, 0)]


def test_gate_closure_regime_and_halts(store: Path) -> None:
    trades = scan_trades(store, start=START)
    spec = load_venue_specs("OMIE", CONFIG)["ES"]
    assert checks.trades_in_halts(trades, spec).is_empty()
    regime = checks.gate_closure_regime(trades)
    q4 = regime.filter(pl.col("quarter") == 4)
    assert q4.get_column("min_lead_min").to_list() == [225.0]
    assert q4.get_column("regime").to_list() == ["24 hourly rounds"]


def test_qa_command_writes_report_csv_and_results(store: Path, tmp_path: Path) -> None:
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    (config / "data.yaml").write_text(
        f"store_start: {START}\nbacktest_start: {START}\n"
        f"raw_dir: '{tmp_path / 'raw'}'\nstore_dir: '{store}'\n",
        encoding="utf-8",
    )
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "results.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "phases": {},
                "metrics": {
                    "market.stale": {
                        "value": 1.0,
                        "unit": "x",
                        "n": 1,
                        "n_counts": "days",
                        "window": {"start": "2026-09-02", "end": "2026-09-02"},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    outcome = CliRunner().invoke(
        app, ["qa", "--config-dir", str(config), "--reports-dir", str(reports)]
    )
    assert outcome.exit_code == 0, outcome.output
    assert (reports / "qa.md").read_text(encoding="utf-8").startswith("# Data QA report")
    daily = pl.read_csv(reports / "qa_daily.csv")
    assert daily.height == 2
    assert not any("agent" in c and c != "active_agents" for c in daily.columns)
    metrics = json.loads((reports / "results.json").read_text(encoding="utf-8"))["metrics"]
    assert "market.volume_per_day" in metrics
    assert "market.stale" not in metrics


def _published(month: dt.date) -> PublishedZoneVolume:
    return PublishedZoneVolume(
        month=month,
        export_gwh=1.0,
        import_gwh=0.5,
        internal_gwh=2.0,
        source="synthetic",
        url="https://example.invalid",
    )


def test_zone_volumes_rebuild_export_import_and_internal() -> None:
    month = dt.date(2025, 11, 1)
    days = [month + dt.timedelta(days=i) for i in range(30)]
    trades = pl.LazyFrame(
        {
            "delivery_date": [days[0], days[5], days[29], days[29], dt.date(2025, 12, 1)],
            "energy_mwh": [1000.0, 500.0, 1500.0, 500.0, 9999.0],
            "is_cross_border": [True, True, False, None, True],
            "xb_direction": ["export", "import", None, None, "export"],
        }
    )
    got = zone_volumes(trades, [_published(month)], days)
    store = dict(zip(got.get_column("zone"), got.get_column("store_gwh"), strict=True))
    assert store == {"export": 1.0, "import": 0.5, "internal": 2.0}
    assert got.get_column("diff_gwh").abs().max() == pytest.approx(0.0)
    # A month the store does not cover completely is not compared.
    assert zone_volumes(trades, [_published(month)], days[:-1]).height == 0
