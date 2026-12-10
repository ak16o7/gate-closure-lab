"""Compare the store with figures OMIE publishes (config/qa.yaml)."""

import datetime as dt
from collections.abc import Sequence
from pathlib import Path

import polars as pl
from pydantic import BaseModel, ConfigDict, Field

from gateclosure.config import DEFAULT_CONFIG_DIR, load_yaml_model

ZONES = ("export", "import", "internal")


class PublishedZoneVolume(BaseModel):
    """OMIE's continuous-market energy by trading zone for one delivery month, in GWh."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    month: dt.date
    export_gwh: float = Field(ge=0)
    import_gwh: float = Field(ge=0)
    internal_gwh: float = Field(ge=0)
    source: str
    url: str


class QaReferences(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    published_zone_volumes: tuple[PublishedZoneVolume, ...] = ()
    zone_volume_tolerance_gwh: float = Field(gt=0)


def load_qa_references(config_dir: Path = DEFAULT_CONFIG_DIR) -> QaReferences:
    return load_yaml_model(config_dir / "qa.yaml", QaReferences)


def _month_days(month: dt.date) -> list[dt.date]:
    first = month.replace(day=1)
    following = (first + dt.timedelta(days=32)).replace(day=1)
    return [first + dt.timedelta(days=i) for i in range((following - first).days)]


def zone_volumes(
    trades: pl.LazyFrame,
    published: Sequence[PublishedZoneVolume],
    days: Sequence[dt.date],
) -> pl.DataFrame:
    """Store against published energy by zone, one row per (month, zone), for months whose
    every delivery day is complete in the store. A blank buyer is a MIBEL export, a blank
    seller an import, no blank side internal."""
    complete = set(days)
    rows = []
    for ref in published:
        month_days = _month_days(ref.month)
        if not complete.issuperset(month_days):
            continue
        got = (
            trades.filter(pl.col("delivery_date").is_in(month_days))
            .select(
                pl.col("energy_mwh")
                .filter(pl.col("xb_direction") == "export")
                .sum()
                .alias("export"),
                pl.col("energy_mwh")
                .filter(pl.col("xb_direction") == "import")
                .sum()
                .alias("import"),
                pl.col("energy_mwh")
                .filter(~pl.col("is_cross_border").fill_null(False))
                .sum()
                .alias("internal"),
            )
            .collect()
            .row(0, named=True)
        )
        expected = {
            "export": ref.export_gwh,
            "import": ref.import_gwh,
            "internal": ref.internal_gwh,
        }
        for zone in ZONES:
            store_gwh = float(got[zone] or 0.0) / 1000
            rows.append(
                {
                    "month": ref.month,
                    "zone": zone,
                    "published_gwh": expected[zone],
                    "store_gwh": store_gwh,
                    "diff_gwh": store_gwh - expected[zone],
                }
            )
    schema = {
        "month": pl.Date(),
        "zone": pl.String(),
        "published_gwh": pl.Float64(),
        "store_gwh": pl.Float64(),
        "diff_gwh": pl.Float64(),
    }
    return pl.DataFrame(rows, schema=schema)
