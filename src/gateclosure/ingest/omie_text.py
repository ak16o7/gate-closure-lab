"""Shared helpers for OMIE's semicolon-separated text files."""

import datetime as dt
import re
from dataclasses import dataclass

import polars as pl

ENCODING = "latin-1"
# Spanish number format: decimal comma, optional "." thousands groups ("4.841,69", seen in
# trades of session 2025-07-22). Grouping must be exact, so a stray "." is never guessed at.
DECIMAL_COMMA = r"^-?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?$"
# Decimal point. Intraday auction files drop the leading zero below 1 in absolute value
# (".00", "-.24", first seen in marginalpibc_2025031901.1). Day-ahead files write "0.xx".
DECIMAL_POINT = r"^-?(\d+(\.\d+)?|\.\d+)$"


class OmieFormatError(ValueError):
    """A file does not match the documented OMIE format. Never silently repaired."""


@dataclass(frozen=True)
class TextLines:
    lines: list[str]
    crlf: bool


def split_lines(content: bytes) -> TextLines:
    """Decode latin-1 and split on LF only.

    str.splitlines() would also split on U+0085, which latin-1 produces from byte 0x85.
    """
    text = content.decode(ENCODING)
    raw = text.split("\n")
    crlf = all(line.endswith("\r") for line in raw[:-1]) if len(raw) > 1 else False
    return TextLines(lines=[line.removesuffix("\r") for line in raw], crlf=crlf)


def is_filler(line: str) -> bool:
    """Blank lines and lines made only of ';' (OMIE's end-of-data marker)."""
    return not line.strip() or set(line.strip()) == {";"}


def parse_ddmmyyyy(value: str, what: str) -> dt.date:
    if not re.fullmatch(r"\d{2}/\d{2}/\d{4}", value.strip()):
        raise OmieFormatError(f"{what}: expected dd/mm/yyyy, got {value!r}")
    return dt.datetime.strptime(value.strip(), "%d/%m/%Y").date()  # noqa: DTZ007 - a date


def number(column: str, *, decimal: str) -> pl.Expr:
    """Strictly parse a decimal-comma or decimal-point column to Float64."""
    expr = pl.col(column)
    if decimal == DECIMAL_COMMA:
        expr = expr.str.replace_all(".", "", literal=True).str.replace(",", ".", literal=True)
    return expr.cast(pl.Float64, strict=True)


def check_pattern(frame: pl.DataFrame, column: str, pattern: str, *, file: str) -> None:
    bad = frame.filter(~pl.col(column).str.contains(pattern))
    if bad.height:
        sample = bad.get_column(column).head(3).to_list()
        raise OmieFormatError(f"{file}: {bad.height} values of {column} fail {pattern}: {sample}")
