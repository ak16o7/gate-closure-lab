"""Parser for OMIE continuous-trade files `trades_YYYYMMDD.v` (SPEC 2.2; OMIE file model 5.3.2.7).

The parser only reads and validates; it converts no time zones and assigns no gate
closures (that is the adapter's job). Every row keeps a stable `trade_id`.
"""

import datetime as dt
import hashlib
import zipfile
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from gateclosure.ingest.omie_text import (
    DECIMAL_COMMA,
    OmieFormatError,
    check_pattern,
    is_filler,
    number,
    parse_ddmmyyyy,
    split_lines,
)

EXPECTED_HEADER = (
    "Fecha",
    "Contrato",
    "Agente compra",
    "Unidad compra",
    "Zona compra",
    "Agente venta",
    "Unidad venta",
    "Zona venta",
    "Precio",
    "Cantidad",
    "Momento casación",
)
_FIELDS = (
    "fecha_raw",
    "contract_label_raw",
    "buy_agent",
    "buy_unit",
    "buy_eic",
    "sell_agent",
    "sell_unit",
    "sell_eic",
    "price_raw",
    "cantidad_raw",
    "trade_ts_local_raw",
)
CONTRACT_PATTERN = r"^\d{8} \d{2}:\d{2}[AB]?-\d{8} \d{2}:\d{2}[AB]?$"
TIMESTAMP_PATTERN = r"^\d{2}/\d{2}/\d{4}( \d{2}:\d{2}:\d{2})?$"
_BLANKABLE = ("buy_agent", "buy_unit", "buy_eic", "sell_agent", "sell_unit", "sell_eic")


@dataclass(frozen=True)
class TradesFile:
    session_date: dt.date
    issued_raw: str
    title: str
    crlf: bool
    frame: pl.DataFrame


def trade_ids(session: dt.date, raw_lines: list[str]) -> list[str]:
    """Stable id: hash of session date, raw line and its occurrence among identical lines.

    Identical rows can be genuine (one aggressor filling two resting orders of the same unit
    at the same price within a second), so they keep distinct ids and are not dropped.
    """
    seen: dict[str, int] = {}
    ids: list[str] = []
    for line in raw_lines:
        occurrence = seen.get(line, 0)
        seen[line] = occurrence + 1
        key = f"{session.isoformat()}|{line}|{occurrence}".encode()
        ids.append(hashlib.blake2b(key, digest_size=10).hexdigest())
    return ids


def parse_trades(content: bytes, *, name: str = "trades") -> TradesFile:
    text = split_lines(content)
    lines = text.lines
    if len(lines) < 3:
        raise OmieFormatError(f"{name}: too short to hold the metadata, blank and header lines")
    meta = lines[0].split(";")
    if len(meta) < 5 or not meta[0].startswith("OMIE"):
        raise OmieFormatError(f"{name}: unexpected metadata line {lines[0]!r}")
    session = parse_ddmmyyyy(meta[3], f"{name} metadata session date")
    if lines[1].strip():
        raise OmieFormatError(f"{name}: line 2 should be blank, got {lines[1]!r}")
    header = tuple(lines[2].removesuffix(";").split(";"))
    if header != EXPECTED_HEADER:
        raise OmieFormatError(f"{name}: unexpected header {header}")

    numbered = [(i + 1, line) for i, line in enumerate(lines[3:], start=3) if not is_filler(line)]
    line_numbers = [n for n, _ in numbered]
    raw_lines = [line for _, line in numbered]
    frame = pl.DataFrame(
        {"line_no": line_numbers, "raw_line": raw_lines},
        schema={"line_no": pl.Int32, "raw_line": pl.String},
    )
    separators = frame.select(pl.col("raw_line").str.count_matches(";", literal=True)).to_series()
    bad = frame.filter((separators != len(_FIELDS)) | ~pl.col("raw_line").str.ends_with(";"))
    if bad.height:
        raise OmieFormatError(
            f"{name}: {bad.height} rows do not have {len(_FIELDS)} ';'-terminated fields, "
            f"first at line {bad.item(0, 'line_no')}"
        )

    split = pl.col("raw_line").str.strip_suffix(";").str.split_exact(";", len(_FIELDS) - 1)
    frame = frame.with_columns(split.struct.rename_fields(list(_FIELDS)).alias("f")).unnest("f")
    for column, pattern in (
        ("contract_label_raw", CONTRACT_PATTERN),
        ("trade_ts_local_raw", TIMESTAMP_PATTERN),
        ("price_raw", DECIMAL_COMMA),
        ("cantidad_raw", DECIMAL_COMMA),
    ):
        check_pattern(frame, column, pattern, file=name)
    wrong_session = frame.filter(pl.col("fecha_raw") != session.strftime("%d/%m/%Y"))
    if wrong_session.height:
        raise OmieFormatError(f"{name}: {wrong_session.height} rows with a different Fecha")

    frame = frame.with_columns(
        pl.lit(session).alias("session_date"),
        pl.Series("trade_id", trade_ids(session, raw_lines)),
        number("price_raw", decimal=DECIMAL_COMMA).alias("price_eur_mwh"),
        number("cantidad_raw", decimal=DECIMAL_COMMA).alias("cantidad"),
        *(pl.when(pl.col(c) == "").then(None).otherwise(pl.col(c)).alias(c) for c in _BLANKABLE),
    )
    columns = [
        "trade_id",
        "session_date",
        "line_no",
        "contract_label_raw",
        *_BLANKABLE,
        "price_eur_mwh",
        "cantidad",
        "trade_ts_local_raw",
        "raw_line",
    ]
    return TradesFile(
        session_date=session,
        issued_raw=meta[1],
        title=meta[4],
        crlf=text.crlf,
        frame=frame.select(columns),
    )


def read_zip_member(zip_path: Path, member: str) -> bytes:
    with zipfile.ZipFile(zip_path) as archive:
        return archive.read(member)
