"""Parquet store: partitions by delivery date, session rewrites, completeness."""

import datetime as dt
from pathlib import Path

import polars as pl

from gateclosure.adapters.omie import OmieTradesAdapter
from gateclosure.ingest.omie_trades import parse_trades
from gateclosure.spec import load_venue_specs
from gateclosure.store import (
    complete_delivery_dates,
    save_sessions_index,
    scan_trades,
    trade_files,
    write_session_trades,
)
from omie_synthetic import ES, Trade, trades_file

CONFIG = Path(__file__).resolve().parents[1] / "config"
A = ("AGA", "AGAU01", ES)
B = ("AGB", "AGBU01", ES)
SESSION = dt.date(2026, 9, 2)


def session_frame(trades: list[Trade]) -> pl.DataFrame:
    adapter = OmieTradesAdapter(load_venue_specs("OMIE", CONFIG), quantity_unit="MW")
    return adapter.to_canonical(parse_trades(trades_file(SESSION, trades)).frame)


TODAY = Trade("20260902 11:30-20260902 11:45", A, B, 10.0, 1.0, "02/09/2026 08:00:00")
TOMORROW = Trade("20260903 11:30-20260903 11:45", A, B, 20.0, 1.0, "02/09/2026 16:00:00")


def test_a_session_is_split_across_delivery_partitions(tmp_path: Path) -> None:
    written = write_session_trades(
        session_frame([TOMORROW, TODAY]), tmp_path, SESSION, start=dt.date(2026, 9, 1)
    )
    assert written == [dt.date(2026, 9, 2), dt.date(2026, 9, 3)]
    names = [f"{p.parent.name}/{p.name}" for p in trade_files(tmp_path)]
    assert names == [
        "delivery_date=2026-09-02/session_20260902.parquet",
        "delivery_date=2026-09-03/session_20260902.parquet",
    ]
    only_third = scan_trades(tmp_path, start=dt.date(2026, 9, 3)).collect()
    assert only_third.get_column("price_eur_mwh").to_list() == [20.0]


def test_dates_before_the_window_are_dropped(tmp_path: Path) -> None:
    written = write_session_trades(
        session_frame([TOMORROW, TODAY]), tmp_path, SESSION, start=dt.date(2026, 9, 3)
    )
    assert written == [dt.date(2026, 9, 3)]


def test_rebuilding_a_session_replaces_its_old_partitions(tmp_path: Path) -> None:
    write_session_trades(session_frame([TOMORROW, TODAY]), tmp_path, SESSION, start=SESSION)
    write_session_trades(session_frame([TODAY]), tmp_path, SESSION, start=SESSION)
    assert [p.parent.name for p in trade_files(tmp_path)] == ["delivery_date=2026-09-02"]


def test_a_delivery_date_is_complete_when_both_sessions_are_built(tmp_path: Path) -> None:
    built = {d: {"rows": 1} for d in ("2026-09-01", "2026-09-02", "2026-09-04")}
    save_sessions_index(tmp_path, built)
    assert complete_delivery_dates(tmp_path, start=dt.date(2026, 9, 1)) == [dt.date(2026, 9, 2)]
