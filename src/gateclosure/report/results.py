"""reports/results.json: the single source of every published number.

Every figure in the README and the docs is rendered from this file, never typed by hand.
Every statistic carries its N, what N counts, and the window it was computed over, and the
only confidence intervals it accepts are block-bootstrap intervals by delivery day.

The transforms here are pure. Only `load_results` and `save_results` touch the disk.
"""

import datetime as dt
import json
import re
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION: Literal[1] = 1
FIRST_PHASE = 0
LAST_PHASE = 9  # after the SPEC phases: 6 e·sios, 7 outside option, 8 B3_EXP, 9 physical state

_METRIC_KEY = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Window(_Frozen):
    """Closed window of delivery dates [start, end] that a statistic covers."""

    start: dt.date
    end: dt.date

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.end < self.start:
            raise ValueError(f"window end {self.end} is before its start {self.start}")
        return self


class ConfidenceInterval(_Frozen):
    """Percentile interval from a block bootstrap that resamples blocks of whole delivery days
    (`block_days` consecutive days per block)."""

    low: float
    high: float
    level: float = Field(default=0.95, gt=0.0, lt=1.0)
    method: Literal["block_bootstrap_by_delivery_day"] = "block_bootstrap_by_delivery_day"
    n_resamples: int = Field(ge=1)
    seed: int
    block_days: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def _check_bounds(self) -> Self:
        if self.high < self.low:
            raise ValueError(f"interval high {self.high} is below its low {self.low}")
        return self


class Metric(_Frozen):
    """One published statistic with its unit, sample size and window."""

    value: float
    unit: str = Field(min_length=1)
    n: int = Field(ge=1)
    n_counts: str = Field(min_length=1, description="What N counts, e.g. 'delivery days'.")
    window: Window
    ci: ConfidenceInterval | None = None
    note: str = ""


class PhaseState(StrEnum):
    """Progress of one phase of docs/SPEC.md section 4."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETE = "complete"


class PhaseStatus(_Frozen):
    status: PhaseState
    updated_on: dt.date
    note: str = ""


class Results(_Frozen):
    """Contents of reports/results.json."""

    schema_version: Literal[1] = SCHEMA_VERSION
    phases: dict[str, PhaseStatus] = Field(default_factory=dict)
    metrics: dict[str, Metric] = Field(default_factory=dict)

    @field_validator("phases")
    @classmethod
    def _check_phase_keys(cls, phases: dict[str, PhaseStatus]) -> dict[str, PhaseStatus]:
        valid = {str(p) for p in range(FIRST_PHASE, LAST_PHASE + 1)}
        unknown = sorted(set(phases) - valid)
        if unknown:
            raise ValueError(f"unknown phase keys {unknown}, expected {sorted(valid)}")
        return phases

    @field_validator("metrics")
    @classmethod
    def _check_metric_keys(cls, metrics: dict[str, Metric]) -> dict[str, Metric]:
        bad = sorted(k for k in metrics if not _METRIC_KEY.fullmatch(k))
        if bad:
            raise ValueError(f"metric keys must be dotted snake_case, got {bad}")
        return metrics


def with_phase(
    results: Results, *, phase: int, status: PhaseState, on: dt.date, note: str = ""
) -> Results:
    """Return a copy of `results` with the status of `phase` set."""
    entry = PhaseStatus(status=status, updated_on=on, note=note)
    return Results(phases={**results.phases, str(phase): entry}, metrics=dict(results.metrics))


def with_metric(results: Results, key: str, metric: Metric) -> Results:
    """Return a copy of `results` with `metric` stored under `key` (replacing any old value)."""
    return Results(phases=dict(results.phases), metrics={**results.metrics, key: metric})


def dumps_results(results: Results) -> str:
    """Serialise deterministically: sorted keys, two-space indent, trailing newline."""
    payload = results.model_dump(mode="json")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"


def load_results(path: Path) -> Results:
    """Read results.json. A missing file is an empty result set."""
    if not path.exists():
        return Results()
    return Results.model_validate_json(path.read_bytes())


def save_results(results: Results, path: Path) -> None:
    """Write results.json atomically, with LF line endings on every platform."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(dumps_results(results).encode("utf-8"))
    tmp.replace(path)
