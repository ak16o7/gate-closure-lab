"""Parquet store under data/store/.

Trades are partitioned by delivery date, one file per session that traded the date:
`trades/delivery_date=YYYY-MM-DD/session_YYYYMMDD.parquet`. A session file holds trades for
delivery on D and D+1, so delivery date D is complete once sessions D-1 and D are both built.
`trades/_sessions.json` records which source bytes produced each session.
Price series are small and kept as one Parquet file each.
"""

import datetime as dt
import json
from pathlib import Path
from typing import Any

import polars as pl

TRADES_DIR = "trades"
SESSIONS_INDEX = "_sessions.json"
DAY_AHEAD = "day_ahead.parquet"
INTRADAY_AUCTIONS = "intraday_auctions.parquet"
AUCTION_FILES = "intraday_auction_files.parquet"
CONT_PRICES = "continuous_prices.parquet"
PIBCIC_TOT = "continuous_totals.parquet"
# REE e·sios indicators (imbalance prices, forecasts), optional (config/sources/esios.yaml).
ESIOS = "esios.parquet"
_PARTITION_PREFIX = "delivery_date="


def session_file_name(session: dt.date) -> str:
    return f"session_{session:%Y%m%d}.parquet"


def write_session_trades(
    canonical: pl.DataFrame, store_dir: Path, session: dt.date, *, start: dt.date
) -> list[dt.date]:
    """Replace every partition file of `session`; returns the delivery dates written."""
    root = store_dir / TRADES_DIR
    name = session_file_name(session)
    for old in root.glob(f"{_PARTITION_PREFIX}*/{name}"):
        old.unlink()
    kept = canonical.filter(pl.col("delivery_date") >= start)
    written: list[dt.date] = []
    for (day,), part in sorted(kept.partition_by("delivery_date", as_dict=True).items()):
        assert isinstance(day, dt.date)
        target = root / f"{_PARTITION_PREFIX}{day.isoformat()}" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        part.sort("delivery_start_utc", "trade_ts_utc", "line_no").write_parquet(
            target, compression="zstd", statistics=True
        )
        written.append(day)
    return written


def load_sessions_index(store_dir: Path) -> dict[str, dict[str, Any]]:
    path = store_dir / TRADES_DIR / SESSIONS_INDEX
    if not path.exists():
        return {}
    loaded: dict[str, dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def save_sessions_index(store_dir: Path, index: dict[str, dict[str, Any]]) -> None:
    path = store_dir / TRADES_DIR / SESSIONS_INDEX
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes((json.dumps(index, indent=1, sort_keys=True) + "\n").encode("utf-8"))
    tmp.replace(path)


def complete_delivery_dates(store_dir: Path, *, start: dt.date) -> list[dt.date]:
    """Delivery dates >= start whose two sessions (D-1 and D) are both built."""
    sessions = {dt.date.fromisoformat(k) for k in load_sessions_index(store_dir)}
    one_day = dt.timedelta(days=1)
    return sorted(d for d in sessions if d >= start and d - one_day in sessions)


def trade_files(
    store_dir: Path, *, start: dt.date | None = None, end: dt.date | None = None
) -> list[Path]:
    files = []
    for path in sorted((store_dir / TRADES_DIR).glob(f"{_PARTITION_PREFIX}*/session_*.parquet")):
        day = dt.date.fromisoformat(path.parent.name.removeprefix(_PARTITION_PREFIX))
        if (start is None or day >= start) and (end is None or day <= end):
            files.append(path)
    return files


def scan_trades(
    store_dir: Path, *, start: dt.date | None = None, end: dt.date | None = None
) -> pl.LazyFrame:
    """Lazy scan of canonical trades, pruned to delivery dates in [start, end]."""
    files = trade_files(store_dir, start=start, end=end)
    if not files:
        raise FileNotFoundError(f"no trade partitions under {store_dir / TRADES_DIR}")
    return pl.scan_parquet(files, hive_partitioning=False)


def write_table(frame: pl.DataFrame, store_dir: Path, name: str) -> Path:
    target = store_dir / name
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    frame.write_parquet(tmp, compression="zstd", statistics=True)
    tmp.replace(target)
    return target


def read_table(store_dir: Path, name: str) -> pl.DataFrame:
    return pl.read_parquet(store_dir / name)
