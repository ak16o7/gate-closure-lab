"""Parsers for OMIE price files (SPEC 2.4, 2.5, OMIE file model 5.1.1.1, 5.2.1.1, 5.3.1.1).

* marginalpdbc / marginalpibc: `KIND;` line, rows `Y;M;D;period;PT;ES;`, last line `*`,
  decimal POINT. Column 5 is Portugal and column 6 is Spain (file model 5.1.1.1).
  A file holding only `KIND;` and `*` means the session produced no result.
* precios_pibcic: metadata line, blank line, header, rows with decimal COMMA, final `;` line.
  Morocco (MO) columns are missing in some re-issued files. They are then null.
* pibcic_tot (5.3.2.6): metadata line, header `Ronda;Total;Pais;H1Q1;...`, one row per round,
  total (buys/sells) and country with the power traded per period in MW, decimal COMMA.
"""

import datetime as dt
import re
from dataclasses import dataclass

import polars as pl

from gateclosure.ingest.omie_text import (
    DECIMAL_COMMA,
    DECIMAL_POINT,
    OmieFormatError,
    check_pattern,
    is_filler,
    number,
    parse_ddmmyyyy,
    split_lines,
)

MARGINAL_KINDS = ("MARGINALPDBC", "MARGINALPIBC")
_STAT_NAMES = {"max": "Máximo", "min": "Mínimo", "avg": "Medio"}
_PIBCIC_VALUES = tuple(
    f"{stat}_{zone}_eur_mwh" for stat in ("max", "min", "avg") for zone in ("es", "pt", "mo")
)


def _pibcic_header(zones: tuple[str, ...]) -> tuple[str, ...]:
    values = (f"{_STAT_NAMES[s]}{z.upper()}" for s in _STAT_NAMES for z in zones)
    return ("Año", "Mes", "Día", "Periodo", *values)


# Usual layout, and the layout without Morocco seen in two files re-issued on 20/10/2026
# (delivery 2026-03-11 and 2026-03-27).
PIBCIC_LAYOUTS = {
    _pibcic_header(("es", "pt", "mo")): ("es", "pt", "mo"),
    _pibcic_header(("es", "pt")): ("es", "pt"),
}
PIBCIC_HEADER = _pibcic_header(("es", "pt", "mo"))

_DATE = pl.date(pl.col("y").cast(pl.Int32), pl.col("m").cast(pl.Int8), pl.col("d").cast(pl.Int8))


@dataclass(frozen=True)
class MarginalFile:
    kind: str
    empty: bool
    frame: pl.DataFrame  # delivery_date, period, price_pt_eur_mwh, price_es_eur_mwh


def parse_marginal(content: bytes, *, kind: str, name: str = "marginal") -> MarginalFile:
    if kind not in MARGINAL_KINDS:
        raise ValueError(f"unknown marginal file kind {kind}")
    lines = [line for line in split_lines(content).lines if line.strip()]
    if not lines or lines[0].strip() != f"{kind};":
        raise OmieFormatError(f"{name}: first line should be '{kind};'")
    if lines[-1].strip() != "*":
        raise OmieFormatError(f"{name}: last line should be '*'")
    rows = [line.removesuffix(";").split(";") for line in lines[1:-1]]
    if any(len(row) != 6 for row in rows):
        raise OmieFormatError(f"{name}: rows must have 6 fields")
    raw = pl.DataFrame(
        rows, schema=dict.fromkeys(("y", "m", "d", "period", "pt", "es"), pl.String), orient="row"
    )
    for column in ("pt", "es"):
        check_pattern(raw, column, DECIMAL_POINT, file=name)
    frame = raw.select(
        _DATE.alias("delivery_date"),
        pl.col("period").cast(pl.Int16),
        number("pt", decimal=DECIMAL_POINT).alias("price_pt_eur_mwh"),
        number("es", decimal=DECIMAL_POINT).alias("price_es_eur_mwh"),
    )
    return MarginalFile(kind=kind, empty=frame.is_empty(), frame=frame)


@dataclass(frozen=True)
class ContinuousPricesFile:
    delivery_date: dt.date
    issued_raw: str
    frame: pl.DataFrame  # delivery_date, period, {max,min,avg}_{es,pt,mo}_eur_mwh


def parse_cont_prices(content: bytes, *, name: str = "precios_pibcic") -> ContinuousPricesFile:
    lines = split_lines(content).lines
    if len(lines) < 3:
        raise OmieFormatError(f"{name}: too short")
    meta = lines[0].split(";")
    if len(meta) < 5 or not meta[0].startswith("OMIE"):
        raise OmieFormatError(f"{name}: unexpected metadata line {lines[0]!r}")
    delivery = parse_ddmmyyyy(meta[3], f"{name} metadata delivery date")
    header = tuple(lines[2].removesuffix(";").split(";"))
    zones = PIBCIC_LAYOUTS.get(header)
    if zones is None:
        raise OmieFormatError(f"{name}: unexpected header {header}")
    rows = [line.removesuffix(";").split(";") for line in lines[3:] if not is_filler(line)]
    if any(len(row) != len(header) for row in rows):
        raise OmieFormatError(f"{name}: rows must have {len(header)} fields")
    present = tuple(f"{stat}_{zone}_eur_mwh" for stat in ("max", "min", "avg") for zone in zones)
    columns = ("y", "m", "d", "period", *present)
    raw = pl.DataFrame(rows, schema=dict.fromkeys(columns, pl.String), orient="row")
    for column in present:
        check_pattern(raw, column, DECIMAL_COMMA, file=name)
    frame = raw.select(
        _DATE.alias("delivery_date"),
        pl.col("period").cast(pl.Int16),
        *(
            number(c, decimal=DECIMAL_COMMA).alias(c)
            if c in present
            else pl.lit(None, dtype=pl.Float64).alias(c)
            for c in _PIBCIC_VALUES
        ),
    )
    if frame.filter(pl.col("delivery_date") != delivery).height:
        raise OmieFormatError(f"{name}: rows dated other than the metadata delivery date")
    return ContinuousPricesFile(delivery_date=delivery, issued_raw=meta[1], frame=frame)


_PERIOD_COLUMN = re.compile(r"^H(\d+)(?:Q([1-4]))?$")
TOT_TOTALS = {"Total Compras": "buy", "Total Ventas": "sell"}


@dataclass(frozen=True)
class ContinuousTotalsFile:
    delivery_date: dt.date
    issued_raw: str
    frame: pl.DataFrame  # delivery_date, round, side, country, period, period_minutes, power_mw


def parse_pibcic_tot(content: bytes, *, name: str = "pibcic_tot") -> ContinuousTotalsFile:
    lines = [line for line in split_lines(content).lines if line.strip()]
    if len(lines) < 2:
        raise OmieFormatError(f"{name}: too short")
    meta = lines[0].split(";")
    if len(meta) < 4 or not meta[0].startswith("OMIE"):
        raise OmieFormatError(f"{name}: unexpected metadata line {lines[0]!r}")
    delivery = parse_ddmmyyyy(meta[3], f"{name} metadata delivery date")
    header = [field.strip() for field in lines[1].removesuffix(";").split(";")]
    if [h.lower() for h in header[:3]] not in (
        ["ronda", "total", "pais"],
        ["ronda", "total", "país"],
    ):
        raise OmieFormatError(f"{name}: unexpected header start {header[:3]}")
    periods = []
    quarter_hours = None
    for column in header[3:]:
        match = _PERIOD_COLUMN.fullmatch(column)
        if match is None:
            raise OmieFormatError(f"{name}: unexpected period column {column!r}")
        hour, quarter = int(match.group(1)), match.group(2)
        is_quarter = quarter is not None
        if quarter_hours is None:
            quarter_hours = is_quarter
        elif quarter_hours != is_quarter:
            raise OmieFormatError(f"{name}: mixed hourly and quarter-hourly columns")
        periods.append((hour - 1) * 4 + int(quarter) if is_quarter else hour)
    if periods != list(range(1, len(periods) + 1)):
        raise OmieFormatError(f"{name}: period columns are not consecutive")
    width = 3 + len(periods)
    rows = []
    for line in lines[2:]:
        if is_filler(line):
            continue
        fields = line.removesuffix(";").split(";")
        if len(fields) > width or len(fields) < 3:
            raise OmieFormatError(f"{name}: row has {len(fields)} fields, header has {width}")
        rows.append([f.strip() for f in fields] + [""] * (width - len(fields)))
    value_columns = [f"p{p}" for p in periods]
    raw = pl.DataFrame(
        rows,
        schema=dict.fromkeys(("round", "total", "country", *value_columns), pl.String),
        orient="row",
    )
    unknown = set(raw.get_column("total").unique().to_list()) - set(TOT_TOTALS)
    if unknown:
        raise OmieFormatError(f"{name}: unknown totals {sorted(unknown)}")
    long = raw.unpivot(
        index=["round", "total", "country"], on=value_columns, variable_name="p"
    ).filter(pl.col("value") != "")
    check_pattern(long, "value", DECIMAL_COMMA, file=name)
    frame = long.select(
        pl.lit(delivery).alias("delivery_date"),
        pl.col("round").cast(pl.Int16),
        pl.col("total").replace_strict(TOT_TOTALS).alias("side"),
        pl.col("country"),
        pl.col("p").str.strip_prefix("p").cast(pl.Int16).alias("period"),
        pl.lit(15 if quarter_hours else 60, dtype=pl.Int16).alias("period_minutes"),
        number("value", decimal=DECIMAL_COMMA).alias("power_mw"),
    )
    return ContinuousTotalsFile(delivery_date=delivery, issued_raw=meta[1], frame=frame)
