"""Small helpers to render tables and numbers as Markdown."""

import datetime as dt
from collections.abc import Sequence
from typing import Any

import polars as pl


def fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:,.{digits}f}"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, dt.datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, dt.date | dt.time):
        return value.isoformat()
    return str(value)


def pct(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{100 * value:.{digits}f}%"


def table(headers: Sequence[str], rows: Sequence[Sequence[Any]], digits: int = 2) -> str:
    head = "| " + " | ".join(headers) + " |"
    rule = "|" + "|".join("---" for _ in headers) + "|"
    body = ["| " + " | ".join(fmt(v, digits) for v in row) + " |" for row in rows]
    return "\n".join([head, rule, *body])


def frame_table(frame: pl.DataFrame, digits: int = 2) -> str:
    return table(frame.columns, frame.rows(), digits)


def date_list(days: Sequence[dt.date], limit: int = 12) -> str:
    if not days:
        return "none"
    shown = ", ".join(d.isoformat() for d in days[:limit])
    return shown + (f" and {len(days) - limit} more" if len(days) > limit else "")
