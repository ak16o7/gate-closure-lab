"""A synthetic two-day OMIE store, built from raw files through the real build pipeline."""

import datetime as dt
import zipfile
from collections import defaultdict
from pathlib import Path

from gateclosure.adapters.omie import OmieTradesAdapter
from gateclosure.ingest.build import build_prices, build_trades
from gateclosure.spec import load_venue_specs
from omie_synthetic import (
    ES,
    Trade,
    empty_marginal_file,
    marginal_file,
    pibcic_file,
    pibcic_tot_file,
    trades_file,
)

CONFIG = Path(__file__).resolve().parents[1] / "config"
START = dt.date(2026, 9, 2)
DAYS = (dt.date(2026, 9, 2), dt.date(2026, 9, 3))
A1 = ("AGA", "AGAU01", ES)
A2 = ("AGA", "AGAU02", ES)
B = ("AGB", "AGBU01", ES)
C = ("AGC", "AGCU01", ES)

SESSIONS: dict[dt.date, list[Trade]] = {
    dt.date(2026, 9, 1): [
        Trade("20260902 11:30-20260902 11:45", A1, B, 50.0, 2.0, "01/09/2026 16:00:00"),
    ],
    dt.date(2026, 9, 2): [
        # 30 min before the 10:00 gate closure of hour 11; foreign buyer (export).
        Trade("20260902 11:30-20260902 11:45", None, B, 60.0, 1.0, "02/09/2026 09:30:00"),
        # same agent on both sides
        Trade("20260902 20:00-20260902 20:15", A1, A2, 70.0, 3.0, "02/09/2026 12:00:00"),
        Trade("20260903 08:00-20260903 08:15", B, C, 40.0, 5.0, "02/09/2026 18:00:00"),
    ],
    dt.date(2026, 9, 3): [
        # 15 min before the 07:00 gate closure; foreign seller (import).
        Trade("20260903 08:00-20260903 08:15", C, None, 45.0, 1.0, "03/09/2026 06:45:00"),
        # 120 min before the 21:00 gate closure of hour 22
        Trade("20260903 22:45-20260903 23:00", B, C, -5.0, 0.5, "03/09/2026 19:00:00"),
    ],
}


def contract_period(contract: str) -> tuple[dt.date, int]:
    start = dt.datetime.strptime(contract[:14], "%Y%m%d %H:%M")  # noqa: DTZ007
    return start.date(), start.hour * 4 + start.minute // 15 + 1


def write_raw(raw: Path) -> None:
    (raw / "trades").mkdir(parents=True)
    with zipfile.ZipFile(raw / "trades" / "trades_202609.zip", "w") as archive:
        for session, trades in SESSIONS.items():
            archive.writestr(f"trades_{session:%Y%m%d}.1", trades_file(session, trades))

    by_period: dict[tuple[dt.date, int], list[Trade]] = defaultdict(list)
    for trades in SESSIONS.values():
        for trade in trades:
            by_period[contract_period(trade.contract)].append(trade)

    for name in ("marginalpdbc", "marginalpibc", "precios_pibcic", "pibcic_tot"):
        (raw / name).mkdir()
    for day in DAYS:
        # PT splits from ES in the first hour.
        rows = [(day, p, 40.0 if p <= 4 else 50.0, 50.0) for p in range(1, 97)]
        (raw / "marginalpdbc" / f"marginalpdbc_{day:%Y%m%d}.1").write_bytes(
            marginal_file("MARGINALPDBC", rows)
        )
        prices = []
        buys: dict[int, float] = defaultdict(float)
        sells: dict[int, float] = defaultdict(float)
        for (d, period), trades in sorted(by_period.items()):
            if d != day:
                continue
            vwap = sum(t.price * t.qty for t in trades) / sum(t.qty for t in trades)
            prices.append(
                (period, max(t.price for t in trades), min(t.price for t in trades), vwap)
            )
            for t in trades:
                if t.buy is not None:
                    buys[period] += t.qty
                if t.sell is not None:
                    sells[period] += t.qty
        traded = {p for p, *_ in prices}
        prices += [(p, 0.0, 0.0, 0.0) for p in range(1, 97) if p not in traded]
        (raw / "precios_pibcic" / f"precios_pibcic_{day:%Y%m%d}.1").write_bytes(
            pibcic_file(day, sorted(prices))
        )
        (raw / "pibcic_tot" / f"pibcic_tot_{day:%Y%m%d}.1").write_bytes(
            pibcic_tot_file(
                day,
                [(1, "Total Compras", "ES", dict(buys)), (1, "Total Ventas", "ES", dict(sells))],
            )
        )
    ida = [(DAYS[1], p, 45.0, 45.0) for p in range(1, 97)]
    pibc = raw / "marginalpibc"
    (pibc / "marginalpibc_2026090301.1").write_bytes(marginal_file("MARGINALPIBC", ida))
    (pibc / "marginalpibc_2026090201.1").write_bytes(empty_marginal_file("MARGINALPIBC"))


def build_store(root: Path) -> Path:
    """Write the raw files under root/raw and build root/store from them."""
    write_raw(root / "raw")
    specs = load_venue_specs("OMIE", CONFIG)
    adapter = OmieTradesAdapter(specs, quantity_unit="MW")
    build_trades(root / "raw", root / "store", adapter, start=START)
    build_prices(root / "raw", root / "store", specs, start=START)
    return root / "store"
