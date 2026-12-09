"""File catalogue of a public data source: which files exist for a window, and their URLs."""

import datetime as dt
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from gateclosure.config import DEFAULT_CONFIG_DIR, load_yaml_model


class Granularity(StrEnum):
    MONTH = "month"
    DAY = "day"
    DAY_SESSION = "day_session"


class DatasetSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    parents: str
    granularity: Granularity
    filename: str
    sessions: tuple[int, ...] = ()


class SourceSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    download_url: HttpUrl
    user_agent: str
    min_interval_seconds: float = Field(ge=1.0)
    timeout_seconds: float = Field(gt=0)
    max_retries: int = Field(ge=0)
    backoff_base_seconds: float = Field(gt=0)
    datasets: dict[str, DatasetSpec]
    trades_quantity_unit: Literal["MW", "MWh"]


class FileRequest(BaseModel):
    """One remote file: where it comes from and where it is cached under the raw directory."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset: str
    filename: str
    url: str
    period_start: dt.date
    period_end: dt.date

    @property
    def relpath(self) -> str:
        return f"{self.dataset}/{self.filename}"


def load_source(name: str, config_dir: Path = DEFAULT_CONFIG_DIR) -> SourceSpec:
    return load_yaml_model(config_dir / "sources" / f"{name}.yaml", SourceSpec)


def _months(start: dt.date, end: dt.date) -> Iterator[dt.date]:
    month = start.replace(day=1)
    while month <= end:
        yield month
        month = (month + dt.timedelta(days=32)).replace(day=1)


def month_end(month: dt.date) -> dt.date:
    return (month.replace(day=1) + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)


def _days(start: dt.date, end: dt.date) -> Iterator[dt.date]:
    for offset in range((end - start).days + 1):
        yield start + dt.timedelta(days=offset)


def plan_requests(
    source: SourceSpec, dataset: str, start: dt.date, end: dt.date
) -> list[FileRequest]:
    """All files of `dataset` that cover dates in [start, end], oldest first."""
    spec = source.datasets[dataset]
    base = str(source.download_url)
    requests: list[FileRequest] = []

    def add(filename: str, first: dt.date, last: dt.date) -> None:
        url = f"{base}?parents={spec.parents}&filename={filename}"
        requests.append(
            FileRequest(
                dataset=dataset, filename=filename, url=url, period_start=first, period_end=last
            )
        )

    if spec.granularity is Granularity.MONTH:
        for month in _months(start, end):
            add(spec.filename.format(yyyymm=f"{month:%Y%m}"), month, month_end(month))
    elif spec.granularity is Granularity.DAY:
        for day in _days(start, end):
            add(spec.filename.format(yyyymmdd=f"{day:%Y%m%d}"), day, day)
    else:
        for day in _days(start, end):
            for session in spec.sessions:
                add(spec.filename.format(yyyymmdd=f"{day:%Y%m%d}", session=session), day, day)
    return requests
