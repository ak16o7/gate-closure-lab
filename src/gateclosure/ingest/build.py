"""Build the Parquet store from cached raw files: raw bytes -> parser -> adapter -> store."""

import datetime as dt
import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

from gateclosure.adapters.base import TradesAdapter
from gateclosure.ingest.omie_download import session_days_in_zip
from gateclosure.ingest.omie_prices import parse_cont_prices, parse_marginal, parse_pibcic_tot
from gateclosure.ingest.omie_trades import parse_trades, read_zip_member
from gateclosure.ingest.sources import latest_versions
from gateclosure.schema import PRICE_SERIES, conform
from gateclosure.spec import MarketSpec
from gateclosure.store import (
    AUCTION_FILES,
    CONT_PRICES,
    DAY_AHEAD,
    INTRADAY_AUCTIONS,
    PIBCIC_TOT,
    load_sessions_index,
    save_sessions_index,
    write_session_trades,
    write_table,
)
from gateclosure.timeutil import period_start_expr

_PIBC_NAME = re.compile(r"^marginalpibc_(\d{8})(\d{2})\.\d+$")


@dataclass
class BuildSummary:
    sessions_built: int = 0
    sessions_skipped: int = 0
    tables: dict[str, int] = field(default_factory=dict)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_trades(
    raw_dir: Path,
    store_dir: Path,
    adapter: TradesAdapter,
    *,
    start: dt.date,
    log: Callable[[str], None] = lambda _: None,
) -> BuildSummary:
    """Parse every session needed for delivery dates >= start; skip unchanged sessions."""
    summary = BuildSummary()
    index = load_sessions_index(store_dir)
    first_session = start - dt.timedelta(days=1)
    for zip_path in sorted((raw_dir / "trades").glob("trades_*.zip")):
        zip_sha = _sha256(zip_path)
        for session in session_days_in_zip(zip_path):
            if session < first_session:
                continue
            key = session.isoformat()
            if index.get(key, {}).get("source_sha256") == zip_sha:
                summary.sessions_skipped += 1
                continue
            member = f"trades_{session:%Y%m%d}.1"
            parsed = parse_trades(read_zip_member(zip_path, member), name=member)
            canonical = adapter.to_canonical(parsed.frame)
            written = write_session_trades(canonical, store_dir, session, start=start)
            index[key] = {
                "source": f"{zip_path.name}/{member}",
                "source_sha256": zip_sha,
                "rows": parsed.frame.height,
                "crlf": parsed.crlf,
                "title": parsed.title,
                "issued": parsed.issued_raw,
                "delivery_dates": [d.isoformat() for d in written],
            }
            save_sessions_index(store_dir, index)
            summary.sessions_built += 1
            log(f"built session {key}: {parsed.frame.height} trades")
    return summary


def _long_prices(wide: pl.DataFrame, specs: Mapping[str, MarketSpec], series: str) -> pl.DataFrame:
    """Wide PT/ES price columns -> one row per (delivery period, zone), with UTC times."""
    frames = []
    for zone, spec in specs.items():
        column = f"price_{zone.lower()}_eur_mwh"
        if column not in wide.columns:
            continue
        dates = wide.get_column("delivery_date").unique().to_list()
        minutes = {d: spec.resolution_minutes(series, d) for d in dates}
        part = wide.with_columns(
            pl.col("delivery_date")
            .replace_strict(minutes, return_dtype=pl.Int16)
            .alias("period_minutes"),
            pl.lit(zone).alias("zone"),
            pl.col(column).alias("price_eur_mwh"),
        )
        starts = [
            part.filter(pl.col("period_minutes") == m).with_columns(
                period_start_expr("delivery_date", "period", spec.tz, m).alias("delivery_start_utc")
            )
            for m in sorted(set(minutes.values()))
        ]
        part = pl.concat(starts).with_columns(
            (
                pl.col("delivery_start_utc")
                + pl.duration(minutes=pl.col("period_minutes").cast(pl.Int64))
            ).alias("delivery_end_utc")
        )
        frames.append(part)
    return pl.concat(frames)


def build_day_ahead(
    raw_dir: Path, specs: Mapping[str, MarketSpec], *, start: dt.date
) -> pl.DataFrame:
    wide = []
    for path in latest_versions((raw_dir / "marginalpdbc").glob("marginalpdbc_*")):
        parsed = parse_marginal(path.read_bytes(), kind="MARGINALPDBC", name=path.name)
        wide.append(parsed.frame.with_columns(pl.lit(path.name).alias("source_file")))
    frame = pl.concat(wide).filter(pl.col("delivery_date") >= start)
    long = _long_prices(frame, specs, "day_ahead")
    return conform(long, PRICE_SERIES).with_columns(long.get_column("source_file"))


def build_intraday_auctions(
    raw_dir: Path, specs: Mapping[str, MarketSpec], *, start: dt.date
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """(prices, files): prices per auction and period; one row per file incl. empty ones."""
    wide, files = [], []
    for path in latest_versions((raw_dir / "marginalpibc").glob("marginalpibc_*")):
        match = _PIBC_NAME.match(path.name)
        if not match:
            raise ValueError(f"unexpected intraday auction file name {path.name}")
        file_date = dt.datetime.strptime(match.group(1), "%Y%m%d").date()  # noqa: DTZ007
        session = int(match.group(2))
        parsed = parse_marginal(path.read_bytes(), kind="MARGINALPIBC", name=path.name)
        files.append(
            {
                "file": path.name,
                "file_date": file_date,
                "auction": f"IDA{session}",
                "empty": parsed.empty,
                "rows": parsed.frame.height,
                "rows_off_file_date": parsed.frame.filter(
                    pl.col("delivery_date") != file_date
                ).height,
            }
        )
        if not parsed.empty:
            wide.append(parsed.frame.with_columns(pl.lit(f"IDA{session}").alias("auction")))
    frame = pl.concat(wide).filter(pl.col("delivery_date") >= start)
    long = _long_prices(frame, specs, "intraday_auction")
    prices = conform(long, PRICE_SERIES).with_columns(long.get_column("auction"))
    return prices, pl.DataFrame(files).filter(pl.col("file_date") >= start)


def build_continuous_prices(
    raw_dir: Path, specs: Mapping[str, MarketSpec], *, start: dt.date
) -> pl.DataFrame:
    """OMIE's published per-period max/min/VWAP of the continuous market (validation anchor)."""
    spec = next(iter(specs.values()))
    frames = []
    for path in latest_versions((raw_dir / "precios_pibcic").glob("precios_pibcic_*")):
        parsed = parse_cont_prices(path.read_bytes(), name=path.name)
        if parsed.delivery_date < start:
            continue
        minutes = spec.resolution_minutes("continuous_prices", parsed.delivery_date)
        frames.append(
            parsed.frame.with_columns(
                pl.lit(minutes, dtype=pl.Int16).alias("period_minutes"),
                period_start_expr("delivery_date", "period", spec.tz, minutes).alias(
                    "delivery_start_utc"
                ),
            )
        )
    return pl.concat(frames)


def build_continuous_totals(
    raw_dir: Path, specs: Mapping[str, MarketSpec], *, start: dt.date
) -> pl.DataFrame | None:
    """OMIE's per-round, per-country totals traded in the continuous market (MW), if fetched."""
    spec = next(iter(specs.values()))
    frames = []
    for path in latest_versions((raw_dir / "pibcic_tot").glob("pibcic_tot_*")):
        parsed = parse_pibcic_tot(path.read_bytes(), name=path.name)
        if parsed.delivery_date < start:
            continue
        minutes = parsed.frame.get_column("period_minutes")
        if minutes.len() and minutes.item(0) != spec.resolution_minutes(
            "continuous_prices", parsed.delivery_date
        ):
            raise ValueError(f"{path.name}: period length differs from the market spec")
        frames.append(
            parsed.frame.with_columns(
                period_start_expr(
                    "delivery_date",
                    "period",
                    spec.tz,
                    int(minutes.item(0)) if minutes.len() else 15,
                ).alias("delivery_start_utc")
            )
        )
    return pl.concat(frames) if frames else None


def build_prices(
    raw_dir: Path, store_dir: Path, specs: Mapping[str, MarketSpec], *, start: dt.date
) -> dict[str, int]:
    day_ahead = build_day_ahead(raw_dir, specs, start=start)
    auctions, auction_files = build_intraday_auctions(raw_dir, specs, start=start)
    cont = build_continuous_prices(raw_dir, specs, start=start)
    for frame, name in (
        (day_ahead, DAY_AHEAD),
        (auctions, INTRADAY_AUCTIONS),
        (auction_files, AUCTION_FILES),
        (cont, CONT_PRICES),
    ):
        write_table(frame, store_dir, name)
    built = {
        DAY_AHEAD: day_ahead.height,
        INTRADAY_AUCTIONS: auctions.height,
        AUCTION_FILES: auction_files.height,
        CONT_PRICES: cont.height,
    }
    totals = build_continuous_totals(raw_dir, specs, start=start)
    if totals is not None:
        write_table(totals, store_dir, PIBCIC_TOT)
        built[PIBCIC_TOT] = totals.height
    return built
