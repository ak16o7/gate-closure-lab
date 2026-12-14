"""OMIE's register of offering units (LISTA_UNIDADES), the source of the archetypes.

OMIE publishes the register as an Excel file linked from https://www.omie.es/en/list-agents
("List of units"). The sheet opens with a title block, then a header row starting with
CODIGO, then one row per unit: CODIGO, DESCRIPCIÓN, AGENTE PROPIETARIO, PORCENTAJE PROPIEDAD,
TIPO UNIDAD, ZONA/FRONTERA, TECNOLOGÍA. Only the code, unit type, zone and technology are
kept: descriptions and owners name firms and never leave this module.
"""

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path

import polars as pl

CODE = "CODIGO"
KEEP = {
    "CODIGO": "unit",
    "TIPO UNIDAD": "unit_type",
    "ZONA/FRONTERA": "zone",
    "TECNOLOGÍA": "technology",
}
_ISSUED = re.compile(r"(\d{2}/\d{2}/\d{4})")
_SNAPSHOT_DATE = re.compile(r"_(\d{8})\.[A-Za-z]+$")


@dataclass(frozen=True)
class UnitRegister:
    units: pl.DataFrame  # unit, unit_type, zone, technology (one row per unit code)
    issued_on: dt.date | None  # "Fecha Emisión" printed on the sheet
    fetched_on: dt.date  # date in the snapshot's file name
    duplicate_codes: int  # codes listed more than once (first row kept)


def read_grid(path: Path) -> pl.DataFrame:
    """The first sheet as a grid of strings, with no header (the title block comes first)."""
    return pl.read_excel(
        path, engine="calamine", has_header=False, read_options={"dtypes": "string"}
    )


def _header(cell: object) -> str:
    return " ".join(str(cell).split()) if cell is not None else ""


def parse_units(grid: pl.DataFrame) -> tuple[pl.DataFrame, dt.date | None, int]:
    """(units, issue date, duplicate codes) from the grid of a LISTA_UNIDADES sheet."""
    rows = grid.rows()
    try:
        head = next(i for i, row in enumerate(rows) if _header(row[0]) == CODE)
    except StopIteration:
        raise ValueError("no header row starting with CODIGO in the unit register") from None
    names = [_header(cell) for cell in rows[head]]
    missing = [name for name in KEEP if name not in names]
    if missing:
        raise ValueError(f"unit register lacks columns {missing}")
    issued = None
    for row in rows[:head]:
        for cell in row:
            text = _header(cell)
            if text.startswith("Fecha") and (match := _ISSUED.search(text)):
                issued = dt.datetime.strptime(match.group(1), "%d/%m/%Y").date()  # noqa: DTZ007
    columns = {grid.columns[names.index(name)]: alias for name, alias in KEEP.items()}
    body = (
        grid.slice(head + 1)
        .select(list(columns))
        .rename(columns)
        .with_columns(pl.all().str.strip_chars())
        .filter(pl.col("unit").is_not_null() & (pl.col("unit") != ""))
    )
    unique = body.unique("unit", keep="first", maintain_order=True)
    return unique, issued, body.height - unique.height


def latest_snapshot(raw_dir: Path, dataset: str) -> Path:
    """The newest dated copy of `dataset` under raw_dir (file names end _YYYYMMDD.ext)."""
    dated = [
        (match.group(1), path)
        for path in (raw_dir / dataset).glob("*")
        if (match := _SNAPSHOT_DATE.search(path.name))
    ]
    if not dated:
        raise FileNotFoundError(
            f"no snapshot of {dataset} under {raw_dir / dataset}. Run "
            f"`gateclosure download --dataset {dataset}`"
        )
    return max(dated)[1]


def load_register(raw_dir: Path, dataset: str) -> UnitRegister:
    path = latest_snapshot(raw_dir, dataset)
    match = _SNAPSHOT_DATE.search(path.name)
    assert match is not None
    fetched = dt.datetime.strptime(match.group(1), "%Y%m%d").date()  # noqa: DTZ007
    units, issued, duplicates = parse_units(read_grid(path))
    return UnitRegister(
        units=units, issued_on=issued, fetched_on=fetched, duplicate_codes=duplicates
    )
