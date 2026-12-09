"""Small helpers to render tables and numbers as Markdown."""

import datetime as dt
from collections.abc import Sequence
from typing import Any

import polars as pl

from gateclosure.report.results import Metric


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


def _cell(text: str) -> str:
    """A literal '|' (as in |price change|) would end the cell, so it is escaped."""
    return text.replace("|", r"\|")


def table(headers: Sequence[str], rows: Sequence[Sequence[Any]], digits: int = 2) -> str:
    head = "| " + " | ".join(_cell(h) for h in headers) + " |"
    rule = "|" + "|".join("---" for _ in headers) + "|"
    body = ["| " + " | ".join(_cell(fmt(v, digits)) for v in row) + " |" for row in rows]
    return "\n".join([head, rule, *body])


def frame_table(frame: pl.DataFrame, digits: int = 2) -> str:
    return table(frame.columns, frame.rows(), digits)


def date_list(days: Sequence[dt.date], limit: int = 12) -> str:
    if not days:
        return "none"
    shown = ", ".join(d.isoformat() for d in days[:limit])
    return shown + (f" and {len(days) - limit} more" if len(days) > limit else "")


def metric_cells(metric: Metric, *, share: bool = False, digits: int = 2) -> list[str]:
    """[value, 95% CI, N, window] of a metric, shares as percentages."""
    if share:
        value = pct(metric.value)
        ci = f"{pct(metric.ci.low)} to {pct(metric.ci.high)}" if metric.ci else "n/a"
    else:
        value = fmt(metric.value, digits)
        ci = (
            f"{fmt(metric.ci.low, digits)} to {fmt(metric.ci.high, digits)}" if metric.ci else "n/a"
        )
    window = f"{metric.window.start} to {metric.window.end}"
    return [value, ci, f"{metric.n:,} {metric.n_counts}", window]
