"""File catalogue of a public data source: which files exist for a window, and their URLs."""

import datetime as dt
import re
from collections.abc import Iterable, Iterator
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from gateclosure.config import DEFAULT_CONFIG_DIR, load_yaml_model


class Granularity(StrEnum):
    MONTH = "month"
    DAY = "day"
    DAY_SESSION = "day_session"
    # One fixed URL whose file the publisher overwrites in place, with no history.
    # Each fetch is kept under its fetch date.
    SNAPSHOT = "snapshot"


class DatasetSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    parents: str = ""
    granularity: Granularity
    filename: str
    sessions: tuple[int, ...] = ()
    # Highest version suffix to try when version 1 of a file is missing (1: no fallback).
    max_version: int = Field(default=1, ge=1)
    # Snapshot datasets only: the fixed URL (other datasets use the source's download_url).
    url: HttpUrl | None = None

    @model_validator(mode="after")
    def _url_only_for_snapshots(self) -> "DatasetSpec":
        snapshot = self.granularity is Granularity.SNAPSHOT
        if snapshot != (self.url is not None):
            raise ValueError("a snapshot dataset needs `url`, and only a snapshot has one")
        if not snapshot and not self.parents:
            raise ValueError("a dated dataset needs `parents`")
        return self


class HttpPolicy(BaseModel):
    """How politely one source is fetched: identity, pace, timeout and retries."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    user_agent: str
    min_interval_seconds: float = Field(ge=1.0)
    timeout_seconds: float = Field(gt=0)
    max_retries: int = Field(ge=0)
    backoff_base_seconds: float = Field(gt=0)


class SourceSpec(HttpPolicy):
    name: str
    download_url: HttpUrl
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


_VERSIONED = re.compile(r"^(?P<stem>.+)\.(?P<version>\d+)$")


def with_version(request: FileRequest, version: int) -> FileRequest:
    """The same file under another version suffix (OMIE republishes some files as .2, .3)."""
    match = _VERSIONED.match(request.filename)
    if match is None:
        raise ValueError(f"{request.filename} has no version suffix")
    filename = f"{match.group('stem')}.{version}"
    return request.model_copy(
        update={
            "filename": filename,
            "url": request.url.replace(f"filename={request.filename}", f"filename={filename}"),
        }
    )


def latest_versions(paths: Iterable[Path]) -> list[Path]:
    """For each file stem, the path with the highest version suffix, sorted by name."""
    best: dict[str, tuple[int, Path]] = {}
    for path in paths:
        match = _VERSIONED.match(path.name)
        if match is None:
            continue
        stem, version = match.group("stem"), int(match.group("version"))
        if stem not in best or version > best[stem][0]:
            best[stem] = (version, path)
    return [best[stem][1] for stem in sorted(best)]


def plan_requests(
    source: SourceSpec, dataset: str, start: dt.date, end: dt.date
) -> list[FileRequest]:
    """All files of `dataset` that cover dates in [start, end], oldest first.

    A snapshot dataset has one file, the copy fetched on `end`.
    """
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

    if spec.granularity is Granularity.SNAPSHOT:
        filename = spec.filename.format(yyyymmdd=f"{end:%Y%m%d}")
        return [
            FileRequest(
                dataset=dataset,
                filename=filename,
                url=str(spec.url),
                period_start=end,
                period_end=end,
            )
        ]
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
