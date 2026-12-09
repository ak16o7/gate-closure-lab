"""OMIE adapter: UTC conversion, DST folds, gate closure, flags (SPEC 2.2, 2.3, 3.1, 3.3)."""

import datetime as dt
from pathlib import Path

import polars as pl
import pytest

from gateclosure.adapters.omie import OmieTradesAdapter, UnknownAreaError
from gateclosure.ingest.omie_trades import parse_trades
from gateclosure.schema import CANONICAL_TRADES
from gateclosure.spec import GateClosureKind, MarketSpec, load_venue_specs
from omie_synthetic import ES, PT, Trade, trades_file

CONFIG = Path(__file__).resolve().parents[1] / "config"
UTC = dt.UTC
A = ("AGA", "AGAU01", ES)
B = ("AGB", "AGBU01", ES)
P = ("AGP", "AGPU01", PT)


@pytest.fixture(scope="module")
def specs() -> dict[str, MarketSpec]:
    return load_venue_specs("OMIE", CONFIG)


def canonical(specs: dict[str, MarketSpec], session: dt.date, trades: list[Trade]) -> pl.DataFrame:
    parsed = parse_trades(trades_file(session, trades)).frame
    return OmieTradesAdapter(specs, quantity_unit="MW").to_canonical(parsed)


def utc(*args: int) -> dt.datetime:
    return dt.datetime(*args, tzinfo=UTC)


def test_output_matches_the_canonical_schema(specs: dict[str, MarketSpec]) -> None:
    out = canonical(
        specs,
        dt.date(2026, 9, 2),
        [Trade("20260902 11:30-20260902 11:45", A, B, 1.0, 1.0, "02/09/2026 08:00:00")],
    )
    assert out.schema == pl.Schema(CANONICAL_TRADES)


def test_all_quarters_of_an_hour_close_together_60_min_before_the_hour(
    specs: dict[str, MarketSpec],
) -> None:
    quarters = [
        f"20260902 11:{m:02d}-20260902 1{1 if m < 45 else 2}:{(m + 15) % 60:02d}"
        for m in (0, 15, 30, 45)
    ]
    out = canonical(
        specs,
        dt.date(2026, 9, 2),
        [Trade(q, A, B, 50.0, 1.0, "02/09/2026 09:00:00") for q in quarters],
    )
    # 11:00 CEST is 09:00 UTC, so every quarter closes at 08:00 UTC (10:00 local)
    assert out.get_column("gate_closure_utc").unique().to_list() == [utc(2026, 9, 2, 8)]
    lead = (
        out.get_column("delivery_start_utc") - out.get_column("gate_closure_utc")
    ).dt.total_minutes()
    assert lead.to_list() == [60, 75, 90, 105]


def test_trade_one_minute_before_closure(specs: dict[str, MarketSpec]) -> None:
    out = canonical(
        specs,
        dt.date(2026, 9, 2),
        [Trade("20260902 11:30-20260902 11:45", A, B, 1.0, 1.0, "02/09/2026 09:59:00")],
    )
    row = out.row(0, named=True)
    assert row["trade_ts_utc"] == utc(2026, 9, 2, 7, 59)
    assert row["minutes_to_gct"] == pytest.approx(1.0)
    assert row["ts_resolution"] == "unambiguous"


def test_midnight_timestamp_without_time_part(specs: dict[str, MarketSpec]) -> None:
    out = canonical(
        specs,
        dt.date(2026, 9, 2),
        [Trade("20260902 11:30-20260902 11:45", A, B, 1.0, 1.0, "02/09/2026")],
    )
    assert out.item(0, "trade_ts_utc") == utc(2026, 9, 1, 22)


def test_autumn_dst_labels_map_to_distinct_utc_quarters(specs: dict[str, MarketSpec]) -> None:
    labels = [
        "20251026 01:45-20251026 02:00A",
        "20251026 02:45A-20251026 02:00B",
        "20251026 02:00B-20251026 02:15B",
        "20251026 02:45B-20251026 03:00",
    ]
    out = canonical(
        specs,
        dt.date(2025, 10, 26),
        [Trade(lbl, A, B, 1.0, 1.0, "25/10/2025 23:00:00") for lbl in labels],
    )
    starts = out.get_column("delivery_start_utc").to_list()
    assert starts == [
        utc(2025, 10, 25, 23, 45),
        utc(2025, 10, 26, 0, 45),
        utc(2025, 10, 26, 1, 0),
        utc(2025, 10, 26, 1, 45),
    ]
    assert out.get_column("product_minutes").to_list() == [15, 15, 15, 15]
    assert out.get_column("delivery_date").unique().to_list() == [dt.date(2025, 10, 26)]


def test_spring_dst_label_spans_the_missing_hour(specs: dict[str, MarketSpec]) -> None:
    out = canonical(
        specs,
        dt.date(2025, 3, 30),
        [Trade("20250330 01:45-20250330 03:00", A, B, 1.0, 1.0, "29/03/2025 23:00:00")],
    )
    assert out.item(0, "product_minutes") == 15
    assert out.item(0, "delivery_start_utc") == utc(2025, 3, 30, 0, 45)


def test_ambiguous_timestamp_resolved_by_gate_closure(specs: dict[str, MarketSpec]) -> None:
    # 02:30 local on 2025-10-26 is 00:30 UTC (fold 0) or 01:30 UTC (fold 1). The 03:00 CET
    # contract (02:00 UTC) closes at 01:00 UTC, so only fold 0 is feasible.
    out = canonical(
        specs,
        dt.date(2025, 10, 26),
        [Trade("20251026 03:00-20251026 03:15", A, B, 1.0, 1.0, "26/10/2025 02:30:00")],
    )
    row = out.row(0, named=True)
    assert row["ts_resolution"] == "fold0"
    assert row["trade_ts_utc"] == utc(2025, 10, 26, 0, 30)
    assert not row["ts_ambiguous"]


def test_ambiguous_timestamp_with_two_feasible_folds_is_left_null(
    specs: dict[str, MarketSpec],
) -> None:
    out = canonical(
        specs,
        dt.date(2025, 10, 26),
        [Trade("20251026 18:00-20251026 18:15", A, B, 1.0, 1.0, "26/10/2025 02:30:00")],
    )
    row = out.row(0, named=True)
    assert row["ts_resolution"] == "ambiguous"
    assert row["ts_ambiguous"]
    assert row["trade_ts_utc"] is None
    assert row["minutes_to_gct"] is None


def test_cross_border_direction_self_trades_and_es_pt(specs: dict[str, MarketSpec]) -> None:
    label = "20260902 11:30-20260902 11:45"
    ts = "02/09/2026 08:00:00"
    out = canonical(
        specs,
        dt.date(2026, 9, 2),
        [
            Trade(label, None, A, 1.0, 1.0, ts),  # blank buyer: Iberia sells abroad
            Trade(label, A, None, 1.0, 1.0, ts),  # blank seller: Iberia buys from abroad
            Trade(label, A, ("AGA", "AGAU02", ES), 1.0, 1.0, ts),  # same agent, other unit
            Trade(label, A, P, 1.0, 1.0, ts),  # Spain buys from Portugal
        ],
    )
    assert out.get_column("is_cross_border").to_list() == [True, True, False, False]
    assert out.get_column("xb_direction").to_list() == ["export", "import", None, None]
    assert out.get_column("is_self_trade").to_list() == [False, False, True, False]
    assert out.get_column("is_es_pt").to_list() == [False, False, False, True]
    assert out.get_column("scope").to_list() == [
        "cross_zonal",
        "cross_zonal",
        "intrazonal",
        "cross_zonal",
    ]
    assert out.get_column("sell_area").to_list() == ["ES", None, "ES", "PT"]


def test_unknown_area_code_fails_loudly(specs: dict[str, MarketSpec]) -> None:
    trade = Trade(
        "20260902 11:30-20260902 11:45",
        A,
        ("AGM", "AGMU01", "10YMA-ONE------O"),
        1.0,
        1.0,
        "02/09/2026 08:00:00",
    )
    with pytest.raises(UnknownAreaError):
        canonical(specs, dt.date(2026, 9, 2), [trade])


def test_quantity_in_mw_gives_energy_over_the_product(specs: dict[str, MarketSpec]) -> None:
    out = canonical(
        specs,
        dt.date(2026, 9, 2),
        [Trade("20260902 11:30-20260902 11:45", A, B, 1.0, 2.0, "02/09/2026 08:00:00")],
    )
    assert out.item(0, "qty_mw") == 2.0
    assert out.item(0, "energy_mwh") == pytest.approx(0.5)


def test_per_product_rule_from_config_changes_gate_closure(specs: dict[str, MarketSpec]) -> None:
    es = specs["ES"]
    rule = es.gate_closure[0].model_copy(update={"effective_to": dt.date(2026, 9, 30)})
    quarterly = rule.model_copy(
        update={
            "name": "96 rounds",
            "kind": GateClosureKind.PER_PRODUCT,
            "effective_from": dt.date(2026, 10, 1),
            "effective_to": None,
        }
    )
    switched = {
        z: s.model_copy(update={"gate_closure": (rule, quarterly)}) for z, s in specs.items()
    }
    out = canonical(
        switched,
        dt.date(2026, 10, 2),
        [Trade("20261002 11:45-20261002 12:00", A, B, 1.0, 1.0, "02/10/2026 08:00:00")],
    )
    # 11:45 CEST is 09:45 UTC; the per-product rule closes it 60 minutes earlier
    assert out.item(0, "gate_closure_utc") == utc(2026, 10, 2, 8, 45)
