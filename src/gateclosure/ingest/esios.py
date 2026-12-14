"""REE's e·sios API: indicator values for Spain, fetched month by month.

API reference: https://api.esios.ree.es/ (read 2026-12-14). `GET /indicators/{id}` with
`start_date` and `end_date` in ISO 8601 returns `{"indicator": {..., "values": [...]}}`.
Each value carries `value`, `datetime`, `datetime_utc`, `geo_id` and `geo_name`. Every
request sends the personal token in the `x-api-key` header. The token is read from the
environment (or the gitignored `.env`), passed only to the HTTP client and never stored,
logged or committed: the manifest records URLs, which carry no token.

The API keeps one value per timestamp, not earlier versions. See reports/qa.md.
"""

import datetime as dt
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl
from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from gateclosure.config import DEFAULT_CONFIG_DIR, load_yaml_model
from gateclosure.ingest.downloader import Outcome, PoliteDownloader
from gateclosure.ingest.sources import FileRequest, HttpPolicy, month_end
from gateclosure.store import ESIOS, write_table

CATALOGUE_DATASET = "esios_catalogue"
VALUE_COLUMNS = pl.Schema(
    {
        "indicator": pl.String(),
        "indicator_id": pl.Int64(),
        "ts_utc": pl.Datetime("us", "UTC"),
        "geo_id": pl.Int64(),
        "geo_name": pl.String(),
        "value": pl.Float64(),
    }
)


class MissingTokenError(RuntimeError):
    """Raised when the API token is not in the environment."""


class EsiosIndicator(BaseModel):
    """One indicator to fetch, with what it means and where that was read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int = Field(gt=0)
    unit: str
    # Length of one value as REE publishes it (15 for quarter-hours, 60 for hours).
    period_minutes: int = Field(gt=0)
    meaning: str
    # Keep only this geography (REE's geo_id). None keeps every geography returned.
    geo_id: int | None = None
    # A month is fetched again until this many days after its end (REE revises values).
    settle_days: int = Field(default=0, ge=0)


class EsiosSpec(HttpPolicy):
    name: str
    base_url: HttpUrl
    token_env: str
    token_header: str
    accept: str
    indicators: dict[str, EsiosIndicator] = Field(default_factory=dict)


def load_esios_spec(config_dir: Path = DEFAULT_CONFIG_DIR) -> EsiosSpec:
    return load_yaml_model(config_dir / "sources" / "esios.yaml", EsiosSpec)


def has_token(spec: EsiosSpec, environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return bool(env.get(spec.token_env))


def esios_headers(spec: EsiosSpec, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Request headers, with the token from `spec.token_env`."""
    env = os.environ if environ is None else environ
    token = env.get(spec.token_env)
    if not token:
        raise MissingTokenError(
            f"{spec.token_env} is not set: put it in the environment or in .env"
        )
    return {
        "Accept": spec.accept,
        "Content-Type": "application/json",
        spec.token_header: token,
    }


def _base(spec: EsiosSpec) -> str:
    return str(spec.base_url).rstrip("/")


def catalogue_request(spec: EsiosSpec, day: dt.date) -> FileRequest:
    """The list of all indicators (id and name), kept per fetch date."""
    return FileRequest(
        dataset=CATALOGUE_DATASET,
        filename=f"indicators_{day:%Y%m%d}.json",
        url=f"{_base(spec)}/indicators",
        period_start=day,
        period_end=day,
    )


def _months(start: dt.date, end: dt.date) -> list[dt.date]:
    months: list[dt.date] = []
    month = start.replace(day=1)
    while month <= end:
        months.append(month)
        month = (month + dt.timedelta(days=32)).replace(day=1)
    return months


def indicator_requests(
    spec: EsiosSpec, name: str, start: dt.date, end: dt.date
) -> list[FileRequest]:
    """One request per UTC calendar month touching [start, end], oldest first."""
    indicator = spec.indicators[name]
    requests: list[FileRequest] = []
    for month in _months(start, end):
        last = month_end(month)
        url = (
            f"{_base(spec)}/indicators/{indicator.id}"
            f"?start_date={month:%Y-%m-%d}T00:00:00Z&end_date={last:%Y-%m-%d}T23:59:59Z"
        )
        if indicator.geo_id is not None:
            url += f"&geo_ids[]={indicator.geo_id}"
        requests.append(
            FileRequest(
                dataset=f"esios/{name}",
                filename=f"{name}_{indicator.id}_{month:%Y%m}.json",
                url=url,
                period_start=month,
                period_end=last,
            )
        )
    return requests


def needs_refresh(request: FileRequest, fetched_at: dt.datetime | None, settle_days: int) -> bool:
    """A month is fetched again while REE may still revise it."""
    if fetched_at is None:
        return True
    settled = request.period_end + dt.timedelta(days=settle_days + 1)
    return fetched_at.date() < settled


def parse_catalogue(path: Path) -> pl.DataFrame:
    """Indicator ids and names from a catalogue snapshot."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = [
        {"indicator_id": int(item["id"]), "name": str(item.get("name") or "")}
        for item in payload.get("indicators", [])
    ]
    return pl.DataFrame(rows, schema={"indicator_id": pl.Int64, "name": pl.String})


def parse_indicator(path: Path, name: str, geo_id: int | None = None) -> pl.DataFrame:
    """Values of one monthly file, in UTC, optionally for one geography."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    indicator = payload["indicator"]
    rows = [
        {
            "indicator": name,
            "indicator_id": int(indicator["id"]),
            "ts_utc": dt.datetime.fromisoformat(str(v["datetime_utc"]).replace("Z", "+00:00")),
            "geo_id": int(v["geo_id"]) if v.get("geo_id") is not None else None,
            "geo_name": v.get("geo_name"),
            "value": float(v["value"]) if v.get("value") is not None else None,
        }
        for v in indicator.get("values", [])
    ]
    frame = pl.DataFrame(rows, schema=VALUE_COLUMNS)
    if geo_id is not None:
        frame = frame.filter(pl.col("geo_id") == geo_id)
    return frame


@dataclass
class EsiosSummary:
    outcomes: dict[str, Outcome] = field(default_factory=dict)

    def count(self, outcome: Outcome) -> int:
        return sum(1 for o in self.outcomes.values() if o is outcome)


def download_indicators(
    downloader: PoliteDownloader,
    spec: EsiosSpec,
    start: dt.date,
    end: dt.date,
    log: Callable[[str], None] = lambda _: None,
) -> EsiosSummary:
    """Fetch every configured indicator month by month. Settled months stay cached."""
    summary = EsiosSummary()
    for name, indicator in spec.indicators.items():
        for request in indicator_requests(spec, name, start, end):
            entry = downloader.manifest.get(request.relpath)
            cached = downloader.is_cached(request)
            fetched_at = entry.fetched_at if cached and entry else None
            force = cached and needs_refresh(request, fetched_at, indicator.settle_days)
            outcome = downloader.fetch(request, force=force)
            summary.outcomes[request.relpath] = outcome
            if outcome is not Outcome.CACHED:
                log(f"{outcome.value:<10} {request.relpath}")
    return summary


def build_esios(raw_dir: Path, store_dir: Path, spec: EsiosSpec) -> pl.DataFrame:
    """All cached indicator values, one row per indicator and timestamp, into the store."""
    frames: list[pl.DataFrame] = []
    for name, indicator in spec.indicators.items():
        pattern = f"{name}_{indicator.id}_*.json"
        for path in sorted((raw_dir / "esios" / name).glob(pattern)):
            frames.append(parse_indicator(path, name, indicator.geo_id))
    if not frames:
        raise FileNotFoundError(f"no ESIOS files under {raw_dir / 'esios'}")
    table = (
        pl.concat(frames)
        .unique(subset=["indicator", "ts_utc", "geo_id"], keep="last", maintain_order=True)
        .sort("indicator", "ts_utc")
    )
    write_table(table, store_dir, ESIOS)
    return table


def wide_values(table: pl.DataFrame, names: list[str]) -> pl.DataFrame:
    """One column per indicator (`ts_utc` plus `names`), for one geography."""
    return (
        table.filter(pl.col("indicator").is_in(names))
        .pivot(on="indicator", index="ts_utc", values="value", aggregate_function="first")
        .sort("ts_utc")
    )
