"""Phase 4 participant flow: register, archetypes, markouts, disclosure, end to end."""

import datetime as dt
import json
import shutil
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from gateclosure.analytics.config import IndicesConfig, load_analytics_config
from gateclosure.cli import app
from gateclosure.flow import register as register_module
from gateclosure.flow.collect import FlowData
from gateclosure.flow.config import (
    FOREIGN,
    UNREGISTERED,
    DisclosureConfig,
    MarkoutConfig,
    load_flow_config,
)
from gateclosure.flow.daily import TRADE_COLUMNS, archetype_table, chunk_flow, reference_prices
from gateclosure.flow.disclosure import (
    DisclosureError,
    allowed_cells,
    complementary_cells,
    keep_allowed,
    merge_archetypes,
)
from gateclosure.flow.register import latest_snapshot, parse_units
from gateclosure.flow.summary import summarize_flow
from gateclosure.ingest.sources import DatasetSpec, Granularity, load_source, plan_requests
from gateclosure.spec import load_market_spec
from gateclosure.stats.bootstrap import load_bootstrap_config
from gateclosure.timeutil import TS_DTYPE
from synthetic_analytics import AGENTS, build_analytics_store

CONFIG = Path(__file__).resolve().parents[1] / "config"
CFG = load_flow_config(CONFIG)
SPEC = load_market_spec("ES", CONFIG)
INDICES = IndicesConfig(id3_minutes=180, id1_minutes=60, spread_threshold_eur_mwh=20)
MADRID = ZoneInfo("Europe/Madrid")
HEADER = [
    "CODIGO",
    "DESCRIPCIÓN",
    "AGENTE PROPIETARIO",
    "PORCENTAJE \nPROPIEDAD",
    "TIPO UNIDAD",
    "ZONA/FRONTERA",
    "TECNOLOGÍA",
]


def register_grid(units: dict[str, str], *, duplicate: str | None = None) -> pl.DataFrame:
    """A grid shaped like OMIE's LISTA_UNIDADES sheet: title block, header, unit rows."""
    width = len(HEADER) + 1
    rows: list[list[str | None]] = [
        ["OMIE - Mercado de electricidad", *[None] * (width - 1)],
        ["Fecha Emisión :09/12/2026 - 15:17", *[None] * (width - 2), "LISTADO"],
        [None] * width,
        [*HEADER, None],
    ]
    for code, tech in units.items():
        rows.append(
            [f" {code} ", "a plant", "a firm", "100", "GENERACION", "ZONA ESPAÑOLA", tech, None]
        )
    if duplicate:
        rows.append(
            [
                duplicate,
                "again",
                "another firm",
                "50",
                "GENERACION",
                "ZONA ESPAÑOLA",
                "Nuclear",
                None,
            ]
        )
    return pl.DataFrame(rows, schema=[f"column_{i}" for i in range(width)], orient="row")


# Register --------------------------------------------------------------------------------------


def test_parse_units_finds_the_header_and_keeps_no_firm_columns() -> None:
    grid = register_grid({"U1": "RE Mercado Eólica", "U2": "Comercializador"}, duplicate="U1")
    units, issued, duplicates = parse_units(grid)
    assert issued == dt.date(2026, 12, 9)
    assert duplicates == 1
    assert units.columns == ["unit", "unit_type", "zone", "technology"]
    assert units.get_column("unit").to_list() == ["U1", "U2"]  # stripped, first row kept
    assert units.filter(pl.col("unit") == "U1").item(0, "technology") == "RE Mercado Eólica"


def test_parse_units_rejects_a_sheet_without_header() -> None:
    grid = register_grid({}).slice(0, 2)
    with pytest.raises(ValueError, match="CODIGO"):
        parse_units(grid)


def test_latest_snapshot_picks_the_newest_dated_copy(tmp_path: Path) -> None:
    folder = tmp_path / "lista_unidades"
    folder.mkdir()
    for name in ("LISTA_UNIDADES_20261201.XLS", "LISTA_UNIDADES_20261209.XLS", "notes.txt"):
        (folder / name).write_bytes(b"x")
    assert latest_snapshot(tmp_path, "lista_unidades").name == "LISTA_UNIDADES_20261209.XLS"
    with pytest.raises(FileNotFoundError, match="gateclosure download --dataset other"):
        latest_snapshot(tmp_path, "other")


def test_snapshot_datasets_are_one_dated_file_at_a_fixed_url() -> None:
    source = load_source("omie", CONFIG)
    [request] = plan_requests(source, "lista_unidades", dt.date(2026, 1, 1), dt.date(2026, 12, 9))
    assert request.filename == "LISTA_UNIDADES_20261209.XLS"
    assert (
        request.url == "https://www.omie.es/sites/default/files/dados/listados/LISTA_UNIDADES.XLS"
    )
    with pytest.raises(ValueError, match="snapshot"):
        DatasetSpec(granularity=Granularity.SNAPSHOT, filename="x_{yyyymmdd}.XLS")
    with pytest.raises(ValueError, match="parents"):
        DatasetSpec(granularity=Granularity.DAY, filename="x_{yyyymmdd}.1")


def test_archetype_table_maps_technologies_and_flags_unmapped() -> None:
    units, _, _ = parse_units(
        register_grid({"S": "RE Mercado Solar Fotovoltáica", "X": "Something new"})
    )
    table = archetype_table(units, CFG).sort("unit")
    assert table.rows() == [("S", "solar", True, False), ("X", "other", True, True)]


def test_shipped_flow_config_maps_each_technology_once() -> None:
    techs = [t for a in CFG.archetypes for t in a.technologies]
    assert len(techs) == len(set(techs))
    assert CFG.order()[-2:] == [UNREGISTERED, FOREIGN]


# Markouts --------------------------------------------------------------------------------------

DAY = dt.date(2026, 3, 4)
START_A = dt.datetime(2026, 3, 4, 12, tzinfo=dt.UTC)
START_B = START_A + dt.timedelta(minutes=15)
GCT = START_A - dt.timedelta(hours=1)  # both contracts of the hour close together


def trade(
    start: dt.datetime,
    minutes_before_gct: float,
    price: float,
    energy: float,
    *,
    buyer: str | None = "A1",
    seller: str | None = "A2",
    self_trade: bool = False,
) -> dict[str, object]:
    return {
        "delivery_date": DAY,
        "delivery_start_utc": start,
        "gate_closure_utc": GCT,
        "trade_ts_utc": GCT - dt.timedelta(minutes=minutes_before_gct),
        "price_eur_mwh": price,
        "energy_mwh": energy,
        "buy_area": "ES" if buyer else None,
        "sell_area": "ES" if seller else None,
        "buy_agent": buyer,
        "sell_agent": seller,
        "buy_unit": f"{buyer}U" if buyer else None,
        "sell_unit": f"{seller}U" if seller else None,
        "is_cross_border": buyer is None or seller is None,
        "is_self_trade": self_trade,
    }


def frame(rows: list[dict[str, object]]) -> pl.DataFrame:
    return (
        pl.DataFrame(rows)
        .with_columns(
            pl.col(c).cast(TS_DTYPE)
            for c in ("delivery_start_utc", "gate_closure_utc", "trade_ts_utc")
        )
        .select(TRADE_COLUMNS)
    )


TRADES = [
    trade(START_A, 40, 50.0, 1.0),
    trade(START_A, 26, 60.0, 1.0),
    trade(START_A, 24, 70.0, 3.0),
    trade(START_A, 10, 80.0, 1.0),
    # Contract B trades inside A's windows: it must never enter A's reference price.
    trade(START_B, 25, 500.0, 5.0),
    trade(START_B, 10, 500.0, 5.0),
]


def test_markouts_look_forward_and_keep_id1_apart() -> None:
    trades = frame(TRADES).sort("delivery_start_utc", "trade_ts_utc")
    id1 = pl.Series([400 / 6] * 4 + [500.0] * 2)
    refs, late = reference_prices(trades, (5, 15, 30), 2.5, id1)
    # Trade at GC-40: +5 -> [GC-37.5, GC-32.5] is empty. +15 -> trades at -26 and -24.
    # +30 -> the trade at -10. All three land before gate closure, so nothing is late.
    assert np.isnan(refs[0, 0])
    assert refs[0, 1] == pytest.approx((60 * 1 + 70 * 3) / 4)
    assert refs[0, 2] == pytest.approx(80.0)
    assert np.isnan(late[0]).all()
    # Trade at GC-10: +5 lands at GC-5, before gate closure, in an empty window. +15 and
    # +30 land after gate closure: no forward markout, and ID1_gct only in the late columns.
    assert np.isnan(refs[3]).all()
    assert np.isnan(late[3, 0])
    assert late[3, 1:].tolist() == pytest.approx([400 / 6] * 2)


def test_a_markout_window_must_start_after_the_trade() -> None:
    m = CFG.markouts.model_dump()
    with pytest.raises(ValidationError, match="half_window_minutes"):
        MarkoutConfig.model_validate({**m, "half_window_minutes": min(m["horizons_minutes"])})


def test_reference_prices_require_contract_time_order() -> None:
    trades = frame(TRADES)
    shuffled = trades.reverse()
    with pytest.raises(ValueError, match="sorted"):
        reference_prices(shuffled, (5,), 2.5, pl.Series([0.0] * shuffled.height))


def _archetypes() -> pl.DataFrame:
    units, _, _ = parse_units(
        register_grid(
            {
                "A1U": "RE Mercado Solar Fotovoltáica",
                "A2U": "Comercializador",
                "A3U": "Ciclo Combinado",
            }
        )
    )
    return archetype_table(units, CFG)


def test_markouts_have_the_right_sign_and_sum_to_zero_over_both_legs() -> None:
    rows = [
        *TRADES,
        trade(START_A, 39, 52.0, 2.0, buyer=None, seller="A3"),  # cross-border import
        trade(START_A, 38, 51.0, 4.0, buyer="A1", seller="A1", self_trade=True),
        trade(START_A, 37, 51.0, 1.0, buyer="A9", seller="A2"),  # A9U is not registered
    ]
    flow = chunk_flow(frame(rows), _archetypes(), CFG, INDICES, MADRID)
    cube = flow.cube
    for h in CFG.markouts.horizons_minutes:
        assert cube.get_column(f"markout_energy_eur_{h}").sum() == pytest.approx(0.0, abs=1e-9)
    # The first trade: A1 (solar) bought 1 MWh at 50. 15 min later the reference is 67.5.
    solar_buy = cube.filter(
        (pl.col("archetype") == "solar") & (pl.col("side") == 1) & (pl.col("bucket") == "30-60")
    )
    first = (67.5 - 50.0) * 1.0
    assert solar_buy.get_column("markout_energy_eur_15").sum() >= first - 1e-9
    archetypes = set(cube.get_column("archetype").to_list())
    assert {"solar", "trading", "thermal", FOREIGN, UNREGISTERED} <= archetypes
    # The self-trade is left out of the cube but counted for its archetype.
    assert flow.self_trades.filter(pl.col("archetype") == "solar").item(0, "self_energy_mwh") == 8.0
    assert cube.get_column("energy_mwh").sum() == pytest.approx(
        2 * sum(r["energy_mwh"] for r in rows if not r["is_self_trade"])  # type: ignore[misc]
    )
    coverage = flow.coverage.row(0, named=True)
    assert coverage["registered_energy_mwh"] < coverage["identified_energy_mwh"]


# Disclosure ------------------------------------------------------------------------------------

RULE = DisclosureConfig(min_agents=3, max_top_agent_share=0.5, fallback="other")


def agents_frame(rows: list[tuple[str, str, float]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=["archetype", "agent", "energy_mwh"], orient="row")


def test_a_dominated_archetype_is_merged_into_the_fallback() -> None:
    agents = agents_frame(
        [("big", "X", 90.0), ("big", "Y", 5.0), ("big", "Z", 5.0)]
        # Ten small agents: "other" still passes after absorbing the dominated group
        # (largest agent 90 of 200).
        + [("other", f"O{i}", 10.0) for i in range(10)]
        + [("wide", f"W{i}", 10.0) for i in range(5)]
    )
    mapping = merge_archetypes(agents, RULE, ["big", "other", "wide"])
    assert mapping == {"big": "other", "other": "other", "wide": "wide"}


def test_a_failing_fallback_stops_publication() -> None:
    agents = agents_frame([("other", "X", 90.0), ("other", "Y", 10.0)])
    with pytest.raises(DisclosureError, match="fallback"):
        merge_archetypes(agents, RULE, ["other"])


def test_failing_cells_are_emptied_but_foreign_cells_kept() -> None:
    agents = agents_frame(
        [("solar", f"S{i}", 10.0) for i in range(3)] + [("wind", "W0", 10.0)]
    ).with_columns(pl.lit(1).alias("hour"))
    table = pl.DataFrame(
        {"archetype": ["solar", "wind", FOREIGN], "hour": [1, 1, 1], "value": [1.0, 2.0, 3.0]}
    )
    allowed = allowed_cells(agents, ["archetype", "hour"], RULE)
    kept, suppressed = keep_allowed(table, allowed, ["archetype", "hour"], ["value"])
    assert kept.get_column("value").to_list() == [1.0, None, 3.0]
    assert suppressed == 1


# End to end ------------------------------------------------------------------------------------

FIRST, LAST = dt.date(2026, 3, 2), dt.date(2026, 3, 9)


@pytest.fixture(scope="module")
def flow_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("flow")
    store = root / "store"
    build_analytics_store(store, SPEC, FIRST, LAST, seed=5)
    config = root / "config"
    shutil.copytree(CONFIG, config)
    (config / "data.yaml").write_text(
        f"store_start: {FIRST}\nbacktest_start: {FIRST}\n"
        f"raw_dir: '{root / 'raw'}'\nstore_dir: '{store}'\n",
        encoding="utf-8",
    )
    (config / "stats.yaml").write_text(
        "bootstrap:\n  n_resamples: 200\n  level: 0.95\n  seed: 3\n", encoding="utf-8"
    )
    snapshot = root / "raw" / "lista_unidades" / "LISTA_UNIDADES_20261209.XLS"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(b"read through the patched reader")
    units = {f"{a}U0": "RE Mercado Solar Fotovoltáica" for a in AGENTS}
    units |= {f"{a}U1": "Comercializador" for a in AGENTS}
    reports = root / "reports"
    reports.mkdir()
    patch = pytest.MonkeyPatch()
    patch.setattr(register_module, "read_grid", lambda _path: register_grid(units))
    try:
        outcome = CliRunner().invoke(
            app,
            [
                "flow",
                "--config-dir",
                str(config),
                "--reports-dir",
                str(reports),
                "--no-images",
                "--workers",
                "1",
            ],
        )
    finally:
        patch.undo()
    assert outcome.exit_code == 0, outcome.output
    return reports


def test_cli_writes_report_metrics_tables_and_charts(flow_run: Path) -> None:
    md = (flow_run / "flow.md").read_text(encoding="utf-8")
    assert "## Findings" in md
    assert md.count("*Implication:*") == 3
    assert "![" not in md
    assert md.count("No PNG in this run") == 4
    metrics = json.loads((flow_run / "results.json").read_text(encoding="utf-8"))["metrics"]
    h = CFG.markouts.headline_horizon_minutes
    for key in (f"flow.solar.sell_markout_h{h}_eur_mwh", f"flow.{FOREIGN}.markout_h{h}_eur_mwh"):
        assert metrics[key]["ci"] is not None
        assert metrics[key]["n"] == 8  # synthetic trades start the day before FIRST
    pages = sorted(p.name for p in (flow_run / "figures").glob("flow_*.html"))
    assert pages == [
        "flow_last_hour.html",
        "flow_markouts.html",
        "flow_net_by_hour.html",
        "flow_solar_path.html",
    ]
    tables = sorted(p.name for p in (flow_run / "flow").glob("*.csv"))
    assert "markouts_by_bucket.csv" in tables


def test_no_agent_or_unit_code_reaches_any_output(flow_run: Path) -> None:
    codes = [*AGENTS, *(f"{a}U{k}" for a in AGENTS for k in (0, 1))]
    for path in flow_run.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            leaked = [c for c in codes if c in text]
            assert not leaked, f"{path.name} contains {leaked}"


def _recoverable(values: dict, hidden: set, constraints: list) -> set:
    """Blank cells a reader could solve for: each constraint's total is published."""
    order = list(values)
    cells = [c for c in order if c in hidden]
    rows = np.array([[1.0 if c in con else 0.0 for c in cells] for con in constraints])
    rows = rows[rows.any(axis=1)]
    rank = np.linalg.matrix_rank(rows)
    eye = np.eye(len(cells))
    return {
        c for i, c in enumerate(cells) if np.linalg.matrix_rank(np.vstack([rows, eye[i]])) == rank
    }


def test_one_blank_cell_in_a_zero_sum_hour_takes_a_second_one_with_it() -> None:
    values = {("solar", 2): -2.7, ("wind", 2): 0.4, ("trading", 2): 2.3}
    values |= {("solar", 3): -1.0, ("wind", 3): 0.5, ("trading", 3): 0.5}
    hours = [[(a, h) for a in ("solar", "wind", "trading")] for h in (2, 3)]
    assert _recoverable(values, {("solar", 2)}, hours) == {("solar", 2)}
    hidden = complementary_cells(values, {("solar", 2)}, hours)
    assert hidden == {("solar", 2), ("wind", 2)}  # the smallest |value| in that hour
    assert not _recoverable(values, hidden, hours)


def test_complementary_cells_also_respect_published_column_totals() -> None:
    archetypes, hours = ("solar", "wind", "trading"), (11, 12)
    values = {
        (a, h): float(i + 1) for i, (a, h) in enumerate((a, h) for a in archetypes for h in hours)
    }
    values[("wind", 11)] = 0.1  # the cheapest partner in hour 11
    rows = [[(a, h) for a in archetypes] for h in hours]
    columns = [[(a, h) for h in hours] for a in archetypes]  # e.g. net over the solar hours
    hidden = complementary_cells(values, {("solar", 11)}, rows + columns)
    assert ("solar", 11) in hidden
    assert len(hidden) == 4  # a 2 x 2 rectangle, the least that hides one cell here
    assert not _recoverable(values, hidden, rows + columns)


def test_two_blank_cells_in_one_hour_need_only_two_more() -> None:
    archetypes = ("solar", "wind", "trading", "unregistered")
    hours = range(6)
    values = {
        (a, h): (-1.0) ** h * (i + 1) * (h + 2) for i, a in enumerate(archetypes) for h in hours
    }
    rows = [[(a, h) for a in archetypes] for h in hours]
    columns = [[(a, h) for h in hours] for a in archetypes]
    hidden = complementary_cells(values, {("solar", 2), ("unregistered", 2)}, rows + columns)
    assert len(hidden) == 4
    assert not _recoverable(values, hidden, rows + columns)


def test_published_flow_tables_give_no_empty_cell_away() -> None:
    """Hours sum to zero, and each archetype's solar-hours and whole-day nets are published:
    no empty cell of the committed net table may follow from those totals."""
    table = pl.read_csv(CONFIG.parent / "reports" / "flow" / "net_by_hour.csv")
    if table.get_column("net_mwh_per_day").null_count() == 0:
        pytest.skip("no empty cell to protect")
    lo, hi = CFG.liquidity.solar_hours
    archetypes = table.get_column("archetype").unique(maintain_order=True).to_list()
    values = {
        (r["archetype"], r["hour"]): r["net_mwh_per_day"] for r in table.iter_rows(named=True)
    }
    hidden = {k for k, v in values.items() if v is None}
    constraints = (
        [[(a, h) for a in archetypes] for h in range(24)]
        + [[(a, h) for h in range(lo, hi + 1)] for a in archetypes]
        + [[(a, h) for h in range(24)] for a in archetypes]
    )
    assert not _recoverable(values, hidden, constraints)


def test_a_withheld_bucket_takes_its_partial_figures_with_it() -> None:
    """Five agents per side overall, but only one pair trades in the last 15 minutes, so the
    0-15 cells fail the rule. The late-trade and last-hour figures add those cells up, so
    they must not be published either."""
    days = [dt.date(2026, 3, n) for n in (3, 4, 5)]
    units = pl.DataFrame(
        [
            {"unit": f"{group}{i}", "archetype": group, "registered": True, "unmapped": False}
            for group in ("solar", "wind")
            for i in range(5)
        ]
    )
    trades = []
    for day in days:
        start = dt.datetime.combine(day, dt.time(13), tzinfo=MADRID).astimezone(dt.UTC)
        gate = start - dt.timedelta(minutes=60)
        for i, minutes, price in [*((j, 40, 50.0) for j in range(5)), (0, 10, 62.0)]:
            trades.append(
                {
                    "delivery_date": day,
                    "delivery_start_utc": start,
                    "gate_closure_utc": gate,
                    "trade_ts_utc": gate - dt.timedelta(minutes=minutes),
                    "price_eur_mwh": price,
                    "energy_mwh": 1.0,
                    "buy_area": "ES",
                    "sell_area": "ES",
                    "buy_agent": f"S{i}",
                    "sell_agent": f"W{i}",
                    "buy_unit": f"solar{i}",
                    "sell_unit": f"wind{i}",
                    "is_cross_border": False,
                    "is_self_trade": False,
                }
            )
    chunk = chunk_flow(
        pl.DataFrame(trades), units, CFG, load_analytics_config(CONFIG).indices, MADRID
    )
    summary = summarize_flow(FlowData(**vars(chunk)), days, CFG, load_bootstrap_config(CONFIG))
    last = summary.tables["markouts_by_bucket"].filter(pl.col("bucket") == "0-15")
    assert set(last["archetype"]) == {"solar", "wind"}
    assert last["energy_mwh"].null_count() == last.height
    partial = (
        ".late_share_h15",
        ".markout_vs_id1_h15_eur_mwh",
        "last_hour_volume",
        "last_hour_share",
    )
    exposed = {key: m.value for key, m in summary.metrics.items() if key.endswith(partial)}
    assert not exposed, exposed
