"""Validation anchor (SPEC 2.4) on real OMIE files under data/raw (skipped when absent, e.g. CI).

For every delivery period, the VWAP of all trades with at least one leg in the zone must
reproduce OMIE's published `Medio<zone>` to 0.005 EUR/MWh, and the maximum and minimum trade
prices must equal `Máximo<zone>` and `Mínimo<zone>`. This locks down the parser, the
time-zone handling (including both DST days) and the VWAP definition.
"""

import datetime as dt
import zipfile
from pathlib import Path

import polars as pl
import pytest

from gateclosure.adapters.omie import OmieTradesAdapter
from gateclosure.config import load_data_config
from gateclosure.ingest.omie_prices import parse_cont_prices
from gateclosure.ingest.omie_trades import parse_trades
from gateclosure.spec import load_venue_specs
from gateclosure.timeutil import period_start_expr, periods_in_day

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
GOLDEN_DAYS = list(load_data_config(ROOT / "config").validation_days)
TOLERANCE_EUR_MWH = 0.005

pytestmark = pytest.mark.golden


def _session_bytes(session: dt.date) -> bytes | None:
    zip_path = RAW / "trades" / f"trades_{session:%Y%m}.zip"
    if not zip_path.exists():
        return None
    with zipfile.ZipFile(zip_path) as archive:
        name = f"trades_{session:%Y%m%d}.1"
        return archive.read(name) if name in archive.namelist() else None


def _delivery_trades(day: dt.date) -> pl.DataFrame:
    specs = load_venue_specs("OMIE", ROOT / "config")
    adapter = OmieTradesAdapter(specs, quantity_unit="MW")
    frames = []
    for session in (day - dt.timedelta(days=1), day):
        content = _session_bytes(session)
        if content is None:
            pytest.skip(f"raw trades for session {session} not available")
        frames.append(adapter.to_canonical(parse_trades(content).frame))
    return pl.concat(frames).filter(pl.col("delivery_date") == day)


def _published(day: dt.date) -> pl.DataFrame:
    path = RAW / "precios_pibcic" / f"precios_pibcic_{day:%Y%m%d}.1"
    if not path.exists():
        pytest.skip(f"{path.name} not available")
    tz = load_venue_specs("OMIE", ROOT / "config")["ES"].tz
    return parse_cont_prices(path.read_bytes()).frame.with_columns(
        period_start_expr("delivery_date", "period", tz, 15).alias("start")
    )


@pytest.mark.parametrize("zone", ["ES", "PT"])
@pytest.mark.parametrize("day", GOLDEN_DAYS, ids=str)
def test_vwap_max_and_min_reproduce_omie_published_prices(day: dt.date, zone: str) -> None:
    trades = _delivery_trades(day)
    published = _published(day)
    tz = load_venue_specs("OMIE", ROOT / "config")["ES"].tz
    assert published.height == periods_in_day(day, tz, 15)

    z = zone.lower()
    mine = (
        trades.filter((pl.col("buy_area") == zone) | (pl.col("sell_area") == zone))
        .group_by(pl.col("delivery_start_utc").alias("start"))
        .agg(
            ((pl.col("price_eur_mwh") * pl.col("qty_mw")).sum() / pl.col("qty_mw").sum()).alias(
                "vwap"
            ),
            pl.col("price_eur_mwh").max().alias("high"),
            pl.col("price_eur_mwh").min().alias("low"),
        )
    )
    joined = published.join(mine, on="start", how="full", coalesce=True)
    assert joined.height == published.height, "trades delivered outside the published periods"

    traded = joined.filter(pl.col("vwap").is_not_null())
    assert traded.height > 0
    worst = traded.select((pl.col("vwap") - pl.col(f"avg_{z}_eur_mwh")).abs().max()).item()
    assert worst <= TOLERANCE_EUR_MWH
    assert (traded.get_column("high") == traded.get_column(f"max_{z}_eur_mwh")).all()
    assert (traded.get_column("low") == traded.get_column(f"min_{z}_eur_mwh")).all()

    # Periods without trades are published as all zeros.
    untraded = joined.filter(pl.col("vwap").is_null())
    for stat in ("max", "min", "avg"):
        assert (untraded.get_column(f"{stat}_{z}_eur_mwh") == 0).all()


def test_at_least_five_validation_days_are_configured() -> None:
    assert len(set(GOLDEN_DAYS)) >= 5
