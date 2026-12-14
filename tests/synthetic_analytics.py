"""A synthetic multi-month store for end-to-end analytics tests, written straight to parquet.

Prices follow the day-ahead price plus a random walk. Trades cluster near gate closure, none
fall inside a scheduled halt, and no cross-border trade falls in the 20 minutes before one
(as in OMIE's files). Agent codes are synthetic.
"""

import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from gateclosure.analytics.prepare import halt_events
from gateclosure.ingest.esios import VALUE_COLUMNS
from gateclosure.spec import MarketSpec
from gateclosure.store import (
    CONT_PRICES,
    DAY_AHEAD,
    ESIOS,
    INTRADAY_AUCTIONS,
    save_sessions_index,
    write_session_trades,
    write_table,
)
from gateclosure.timeutil import TS_DTYPE

MADRID = ZoneInfo("Europe/Madrid")
AGENTS = tuple(f"SYN{i:02d}" for i in range(8))
QUARTER = dt.timedelta(minutes=15)
XB_PAUSE = dt.timedelta(minutes=20)


def periods(day: dt.date) -> list[dt.datetime]:
    """UTC starts of the quarter-hours of a Madrid delivery day (92 or 100 on DST days)."""
    start = dt.datetime.combine(day, dt.time(), MADRID).astimezone(dt.UTC)
    end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), MADRID).astimezone(dt.UTC)
    return [start + i * QUARTER for i in range(int((end - start) / QUARTER))]


def _price_table(rows: list[dict[str, object]]) -> pl.DataFrame:
    return pl.DataFrame(rows).with_columns(
        pl.col("period").cast(pl.Int16),
        pl.col("period_minutes").cast(pl.Int16),
        pl.col("delivery_start_utc").cast(TS_DTYPE),
        pl.col("delivery_end_utc").cast(TS_DTYPE),
    )


def build_analytics_store(
    store_dir: Path, spec: MarketSpec, first: dt.date, last: dt.date, *, seed: int = 7
) -> None:
    rng = np.random.default_rng(seed)
    days = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]
    halts = halt_events(spec, ("IDA2", "IDA3"), days)
    halt_windows: dict[dt.date, list[tuple[dt.datetime, dt.datetime]]] = {}
    for row in halts.iter_rows(named=True):
        halt_windows.setdefault(row["delivery_date"], []).append(
            (row["halt_start_utc"], row["halt_end_utc"])
        )

    contracts: list[dict[str, object]] = []
    da_rows: list[dict[str, object]] = []
    ida_rows: list[dict[str, object]] = []
    trades: list[dict[str, object]] = []
    for day in days:
        for period, start in enumerate(periods(day), start=1):
            hour = start.astimezone(MADRID).hour
            da = 60.0 + 30.0 * np.sin(2 * np.pi * hour / 24) + rng.normal(0, 5)
            base = {
                "delivery_date": day,
                "period": period,
                "period_minutes": 15,
                "delivery_start_utc": start,
                "delivery_end_utc": start + QUARTER,
            }
            contracts.append(base)
            da_rows.append({**base, "zone": "ES", "price_eur_mwh": da, "source_file": "synthetic"})
            ida = da + rng.normal(0, 8)
            for auction in ("IDA2", "IDA3") if hour >= 12 else ("IDA2",):
                ida_rows.append({**base, "zone": "ES", "price_eur_mwh": ida, "auction": auction})

            gct = start.replace(minute=0) - dt.timedelta(hours=1)
            minutes_before = np.sort(720 * rng.beta(1.0, 3.0, size=int(rng.poisson(14)) + 2))[::-1]
            price = da
            for left in minutes_before:
                ts = gct - dt.timedelta(minutes=float(left))
                windows = halt_windows.get(day, [])
                if any(s <= ts <= e for s, e in windows):
                    continue
                price += rng.normal(0, 3)
                buyer, seller = rng.choice(AGENTS, size=2)
                cross_border = rng.random() < 0.35 and not any(
                    s - XB_PAUSE <= ts < s for s, _ in windows
                )
                blank_buyer = cross_border and rng.random() < 0.5
                blank_seller = cross_border and not blank_buyer
                qty_mw = float(rng.choice([0.4, 1.0, 2.0, 4.0, 10.0]))
                trades.append(
                    {
                        "line_no": len(trades),
                        "session_date": ts.astimezone(MADRID).date(),
                        "delivery_date": day,
                        "delivery_start_utc": start,
                        "gate_closure_utc": gct,
                        "trade_ts_utc": ts,
                        "price_eur_mwh": round(price, 2),
                        "energy_mwh": qty_mw / 4,
                        "buy_area": None if blank_buyer else "ES",
                        "sell_area": None if blank_seller else "ES",
                        "buy_agent": None if blank_buyer else str(buyer),
                        "sell_agent": None if blank_seller else str(seller),
                        # Two units per agent, alternating. No random draw, so the trade
                        # stream of earlier fixtures is unchanged.
                        "buy_unit": None if blank_buyer else f"{buyer}U{len(trades) % 2}",
                        "sell_unit": None if blank_seller else f"{seller}U{(len(trades) + 1) % 2}",
                        "is_self_trade": not cross_border and buyer == seller,
                        "is_cross_border": cross_border,
                        "xb_direction": "export"
                        if blank_buyer
                        else ("import" if blank_seller else None),
                    }
                )

    frame = pl.DataFrame(trades).with_columns(
        pl.col("line_no").cast(pl.Int32),
        pl.col("delivery_start_utc").cast(TS_DTYPE),
        pl.col("gate_closure_utc").cast(TS_DTYPE),
        pl.col("trade_ts_utc").cast(TS_DTYPE),
    )
    index: dict[str, dict[str, object]] = {}
    for (session,), part in frame.partition_by("session_date", as_dict=True).items():
        assert isinstance(session, dt.date)
        write_session_trades(part, store_dir, session, start=first)
        index[session.isoformat()] = {"rows": part.height, "source": "synthetic"}
    save_sessions_index(store_dir, index)
    write_table(_price_table(contracts), store_dir, CONT_PRICES)
    write_table(_price_table(da_rows), store_dir, DAY_AHEAD)
    write_table(_price_table(ida_rows), store_dir, INTRADAY_AUCTIONS)


def write_imbalance_prices(
    store: Path, first: dt.date, last: dt.date, long_price: float, short_price: float
) -> None:
    """Constant e·sios imbalance prices (686 long receives, 687 short pays) every 15 min."""
    lo = dt.datetime.combine(first, dt.time(), tzinfo=MADRID).astimezone(dt.UTC)
    hi = dt.datetime.combine(last + dt.timedelta(days=1), dt.time(), tzinfo=MADRID).astimezone(
        dt.UTC
    )
    stamps = pl.datetime_range(lo, hi, "15m", closed="left", eager=True, time_zone="UTC")
    frames = [
        pl.DataFrame(
            {
                "indicator": name,
                "indicator_id": indicator_id,
                "ts_utc": stamps,
                "geo_id": 8741,
                "geo_name": "synthetic",
                "value": value,
            }
        ).cast(dict(VALUE_COLUMNS))  # type: ignore[arg-type]
        for name, indicator_id, value in (
            ("imbalance_long", 686, long_price),
            ("imbalance_short", 687, short_price),
        )
    ]
    write_table(pl.concat(frames), store, ESIOS)
