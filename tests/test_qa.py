"""End-to-end QA on a synthetic two-day store: raw files -> store -> checks -> report."""

import datetime as dt
import json
import shutil
import zipfile
from collections import defaultdict
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from gateclosure.adapters.omie import OmieTradesAdapter
from gateclosure.cli import app
from gateclosure.ingest.build import build_prices, build_trades
from gateclosure.qa import checks
from gateclosure.qa.report import QaResult, run_qa
from gateclosure.spec import load_venue_specs
from gateclosure.stats.bootstrap import BootstrapConfig
from gateclosure.store import scan_trades
from omie_synthetic import (
    ES,
    Trade,
    empty_marginal_file,
    marginal_file,
    pibcic_file,
    pibcic_tot_file,
    trades_file,
)

CONFIG = Path(__file__).resolve().parents[1] / "config"
START = dt.date(2026, 9, 2)
DAYS = (dt.date(2026, 9, 2), dt.date(2026, 9, 3))
A1 = ("AGA", "AGAU01", ES)
A2 = ("AGA", "AGAU02", ES)
B = ("AGB", "AGBU01", ES)
C = ("AGC", "AGCU01", ES)

SESSIONS: dict[dt.date, list[Trade]] = {
    dt.date(2026, 9, 1): [
        Trade("20260902 11:30-20260902 11:45", A1, B, 50.0, 2.0, "01/09/2026 16:00:00"),
    ],
    dt.date(2026, 9, 2): [
        # 30 min before the 10:00 gate closure of hour 11; foreign buyer (export).
        Trade("20260902 11:30-20260902 11:45", None, B, 60.0, 1.0, "02/09/2026 09:30:00"),
        # same agent on both sides
        Trade("20260902 20:00-20260902 20:15", A1, A2, 70.0, 3.0, "02/09/2026 12:00:00"),
        Trade("20260903 08:00-20260903 08:15", B, C, 40.0, 5.0, "02/09/2026 18:00:00"),
    ],
    dt.date(2026, 9, 3): [
        # 15 min before the 07:00 gate closure; foreign seller (import).
        Trade("20260903 08:00-20260903 08:15", C, None, 45.0, 1.0, "03/09/2026 06:45:00"),
        # 120 min before the 21:00 gate closure of hour 22
        Trade("20260903 22:45-20260903 23:00", B, C, -5.0, 0.5, "03/09/2026 19:00:00"),
    ],
}


def _period(contract: str) -> tuple[dt.date, int]:
    start = dt.datetime.strptime(contract[:14], "%Y%m%d %H:%M")  # noqa: DTZ007
    return start.date(), start.hour * 4 + start.minute // 15 + 1


def _write_raw(raw: Path) -> None:
    (raw / "trades").mkdir(parents=True)
    with zipfile.ZipFile(raw / "trades" / "trades_202609.zip", "w") as archive:
        for session, trades in SESSIONS.items():
            archive.writestr(f"trades_{session:%Y%m%d}.1", trades_file(session, trades))

    by_period: dict[tuple[dt.date, int], list[Trade]] = defaultdict(list)
    for trades in SESSIONS.values():
        for trade in trades:
            by_period[_period(trade.contract)].append(trade)

    for name in ("marginalpdbc", "marginalpibc", "precios_pibcic", "pibcic_tot"):
        (raw / name).mkdir()
    for day in DAYS:
        # PT splits from ES in the first hour.
        rows = [(day, p, 40.0 if p <= 4 else 50.0, 50.0) for p in range(1, 97)]
        (raw / "marginalpdbc" / f"marginalpdbc_{day:%Y%m%d}.1").write_bytes(
            marginal_file("MARGINALPDBC", rows)
        )
        prices = []
        buys: dict[int, float] = defaultdict(float)
        sells: dict[int, float] = defaultdict(float)
        for (d, period), trades in sorted(by_period.items()):
            if d != day:
                continue
            vwap = sum(t.price * t.qty for t in trades) / sum(t.qty for t in trades)
            prices.append(
                (period, max(t.price for t in trades), min(t.price for t in trades), vwap)
            )
            for t in trades:
                if t.buy is not None:
                    buys[period] += t.qty
                if t.sell is not None:
                    sells[period] += t.qty
        traded = {p for p, *_ in prices}
        prices += [(p, 0.0, 0.0, 0.0) for p in range(1, 97) if p not in traded]
        (raw / "precios_pibcic" / f"precios_pibcic_{day:%Y%m%d}.1").write_bytes(
            pibcic_file(day, sorted(prices))
        )
        (raw / "pibcic_tot" / f"pibcic_tot_{day:%Y%m%d}.1").write_bytes(
            pibcic_tot_file(
                day,
                [(1, "Total Compras", "ES", dict(buys)), (1, "Total Ventas", "ES", dict(sells))],
            )
        )
    ida = [(DAYS[1], p, 45.0, 45.0) for p in range(1, 97)]
    pibc = raw / "marginalpibc"
    (pibc / "marginalpibc_2026090301.1").write_bytes(marginal_file("MARGINALPIBC", ida))
    (pibc / "marginalpibc_2026090201.1").write_bytes(empty_marginal_file("MARGINALPIBC"))


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("qa")
    _write_raw(root / "raw")
    specs = load_venue_specs("OMIE", CONFIG)
    adapter = OmieTradesAdapter(specs, quantity_unit="MW")
    build_trades(root / "raw", root / "store", adapter, start=START)
    build_prices(root / "raw", root / "store", specs, start=START)
    return root / "store"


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
