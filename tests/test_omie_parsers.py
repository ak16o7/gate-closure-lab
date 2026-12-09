"""Parsers on synthetic files that carry every OMIE format quirk."""

import datetime as dt

import polars as pl
import pytest

from gateclosure.ingest.omie_prices import parse_cont_prices, parse_marginal, parse_pibcic_tot
from gateclosure.ingest.omie_text import OmieFormatError
from gateclosure.ingest.omie_trades import parse_trades
from omie_synthetic import (
    ES,
    PT,
    Trade,
    empty_marginal_file,
    marginal_file,
    pibcic_file,
    pibcic_tot_file,
    trades_file,
)

SESSION = dt.date(2026, 9, 2)
TRADES = [
    # unordered on purpose: a later trade first
    Trade(
        "20260902 21:30-20260902 21:45",
        None,
        ("AGB", "AGBU01", ES),
        282.0,
        0.3,
        "02/09/2026 19:59:55",
    ),
    Trade(
        "20260902 11:30-20260902 11:45",
        ("AGA", "AGAU01", ES),
        ("AGC", "AGCU02", PT),
        106.96,
        0.4,
        "01/09/2026 22:21:14",
    ),
    Trade(
        "20260902 05:15-20260902 05:30",
        ("AGA", "AGAU01", ES),
        ("AGA", "AGAU07", ES),
        -1.5,
        12.0,
        "02/09/2026",
    ),
    Trade(
        "20260903 10:15-20260903 10:30",
        ("AGD", "AGDU01", PT),
        None,
        1234.5,
        100.0,
        "02/09/2026 15:20:00",
    ),
]


def test_parses_latin1_decimal_comma_and_trailing_separators() -> None:
    parsed = parse_trades(trades_file(SESSION, TRADES))
    frame = parsed.frame
    assert parsed.session_date == SESSION
    assert parsed.crlf
    assert parsed.title == "Transacciones realizadas en XBID"
    assert frame.height == len(TRADES)
    assert frame.get_column("price_eur_mwh").to_list() == [282.0, 106.96, -1.5, 1234.5]
    assert frame.get_column("cantidad").to_list() == [0.3, 0.4, 12.0, 100.0]


def test_row_order_is_kept_as_published() -> None:
    frame = parse_trades(trades_file(SESSION, TRADES)).frame
    assert frame.get_column("line_no").to_list() == [4, 5, 6, 7]
    assert frame.get_column("contract_label_raw").head(1).item().startswith("20260902 21:30")


def test_blank_sides_become_null_and_midnight_keeps_its_raw_form() -> None:
    frame = parse_trades(trades_file(SESSION, TRADES)).frame
    first = frame.row(0, named=True)
    assert first["buy_agent"] is None
    assert first["buy_unit"] is None
    assert first["buy_eic"] is None
    assert frame.row(2, named=True)["trade_ts_local_raw"] == "02/09/2026"


def test_lf_only_files_are_flagged() -> None:
    assert not parse_trades(trades_file(SESSION, TRADES, crlf=False)).crlf


def test_trade_ids_are_stable_and_distinct_for_identical_rows() -> None:
    doubled = [TRADES[1], TRADES[1]]
    first = parse_trades(trades_file(SESSION, doubled)).frame.get_column("trade_id").to_list()
    again = parse_trades(trades_file(SESSION, doubled)).frame.get_column("trade_id").to_list()
    assert first == again
    assert len(set(first)) == 2


def test_byte_0x85_in_a_field_does_not_split_the_line() -> None:
    content = trades_file(SESSION, TRADES[:1]).replace(b"AGBU01", b"AGB\x8501")
    frame = parse_trades(content).frame
    assert frame.height == 1
    assert frame.item(0, "sell_unit") == "AGB\x8501"


@pytest.mark.parametrize(
    ("needle", "replacement"),
    [
        (b";282,00;", b";2.82,00;"),  # broken thousands grouping
        (b";282,00;", b";2822.000,00;"),  # broken thousands grouping
        (b";282,00;", b";282.00;"),  # decimal point where a comma is documented
        (b"19:59:55;", b"19:59;"),  # truncated timestamp
        (b"21:45;", b"21:45X;"),  # malformed contract label
        (b";0,3;", b";0,3;;"),  # extra field
    ],
)
def test_malformed_values_raise_instead_of_being_repaired(
    needle: bytes, replacement: bytes
) -> None:
    content = trades_file(SESSION, TRADES[:1]).replace(needle, replacement, 1)
    assert content != trades_file(SESSION, TRADES[:1])
    with pytest.raises(OmieFormatError):
        parse_trades(content)


def test_thousands_separator_in_prices() -> None:
    content = trades_file(SESSION, TRADES[:1]).replace(b";282,00;", b";4.841,69;")
    assert parse_trades(content).frame.item(0, "price_eur_mwh") == pytest.approx(4841.69)


def test_unexpected_header_raises() -> None:
    content = trades_file(SESSION, TRADES).replace(b"Cantidad", b"Energia")
    with pytest.raises(OmieFormatError, match="header"):
        parse_trades(content)


def test_marginal_file_puts_portugal_first_with_decimal_point() -> None:
    day = dt.date(2025, 10, 26)
    content = marginal_file("MARGINALPDBC", [(day, 1, 105.19, 99.5), (day, 100, 88.1, 88.1)])
    parsed = parse_marginal(content, kind="MARGINALPDBC")
    assert not parsed.empty
    assert parsed.frame.row(0) == (day, 1, 105.19, 99.5)
    assert parsed.frame.columns == [
        "delivery_date",
        "period",
        "price_pt_eur_mwh",
        "price_es_eur_mwh",
    ]


def test_star_only_auction_file_means_no_result() -> None:
    parsed = parse_marginal(empty_marginal_file("MARGINALPIBC"), kind="MARGINALPIBC")
    assert parsed.empty
    assert parsed.frame.schema["price_es_eur_mwh"] == pl.Float64


def test_auction_file_values_without_leading_zero() -> None:
    day = dt.date(2025, 3, 19)
    content = b"MARGINALPIBC;\r\n2025;03;19;1;.00;-.24;\r\n2025;03;19;2;-3;12.5;\r\n*\r\n"
    parsed = parse_marginal(content, kind="MARGINALPIBC")
    assert parsed.frame.rows() == [(day, 1, 0.0, -0.24), (day, 2, -3.0, 12.5)]


@pytest.mark.parametrize("bad", ["-", ".", "1.", "--1", "1.2.3", ""])
def test_decimal_point_values_are_strict(bad: str) -> None:
    content = f"MARGINALPIBC;\r\n2025;03;19;1;{bad};1.0;\r\n*\r\n".encode("latin-1")
    with pytest.raises(OmieFormatError):
        parse_marginal(content, kind="MARGINALPIBC")


def test_marginal_file_rejects_decimal_comma() -> None:
    content = marginal_file("MARGINALPDBC", [(dt.date(2026, 9, 2), 1, 1.0, 2.0)]).replace(
        b"1.0;", b"1,0;"
    )
    with pytest.raises(OmieFormatError):
        parse_marginal(content, kind="MARGINALPDBC")


def test_continuous_prices_file() -> None:
    day = dt.date(2026, 9, 2)
    parsed = parse_cont_prices(
        pibcic_file(day, [(1, 224.0, 186.0, 210.77), (2, 241.0, 188.8, -3.5)])
    )
    assert parsed.delivery_date == day
    assert parsed.frame.get_column("avg_es_eur_mwh").to_list() == [210.77, -3.5]
    assert parsed.frame.get_column("avg_pt_eur_mwh").to_list() == [0.0, 0.0]


def test_pibcic_tot_reads_rounds_sides_countries_and_quarter_hour_columns() -> None:
    day = dt.date(2026, 9, 2)
    content = pibcic_tot_file(
        day,
        [
            (1, "Total Compras", "ES", {1: 228.5, 8: 14.0}),
            (1, "Total Ventas", "PT", {2: 1234.5}),
            (2, "Total Compras", "ES", {8: 3.3}),
        ],
    )
    parsed = parse_pibcic_tot(content, name="pibcic_tot_20260902.1")
    assert parsed.delivery_date == day
    frame = parsed.frame.sort("round", "side", "period")
    assert frame.columns == [
        "delivery_date",
        "round",
        "side",
        "country",
        "period",
        "period_minutes",
        "power_mw",
    ]
    assert frame.select("round", "side", "country", "period", "power_mw").rows() == [
        (1, "buy", "ES", 1, 228.5),
        (1, "buy", "ES", 8, 14.0),
        (1, "sell", "PT", 2, 1234.5),
        (2, "buy", "ES", 8, 3.3),
    ]
    assert set(frame.get_column("period_minutes")) == {15}


def test_pibcic_tot_rejects_an_unknown_total() -> None:
    content = pibcic_tot_file(dt.date(2026, 9, 2), [(1, "Total Raro", "ES", {1: 1.0})])
    with pytest.raises(OmieFormatError, match="unknown totals"):
        parse_pibcic_tot(content)


def test_continuous_prices_file_without_morocco_columns() -> None:
    day = dt.date(2026, 3, 11)
    lines = [
        "OMIE - Mercado de electricidad;Fecha Emisión :20/10/2026 - 17:30;;11/03/2026;"
        "Precios Máximos, Mínimos y Medios ponderados del Mercado Continuo;;;;",
        "",
        "Año;Mes;Día;Periodo;MáximoES;MáximoPT;MínimoES;MínimoPT;MedioES;MedioPT;",
        "2026;3;11;1;131,50;107,50;34,20;107,50;110,40;107,50;",
        ";;;;;;;;;;",
        "",
    ]
    parsed = parse_cont_prices("\r\n".join(lines).encode("latin-1"))
    row = parsed.frame.row(0, named=True)
    assert parsed.delivery_date == day
    assert (row["max_es_eur_mwh"], row["min_es_eur_mwh"], row["avg_pt_eur_mwh"]) == (
        131.5,
        34.2,
        107.5,
    )
    assert row["avg_mo_eur_mwh"] is None
    assert parsed.frame.schema["avg_mo_eur_mwh"] == pl.Float64
