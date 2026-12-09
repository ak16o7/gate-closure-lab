"""Data-quality checks over the Parquet store (SPEC 4, Phase 1). Each returns small frames.

Nothing here repairs data: checks only count, compare and report.
"""

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

import polars as pl

from gateclosure.spec import MarketSpec
from gateclosure.timeutil import periods_in_day

VWAP_TOLERANCE_EUR_MWH = 0.005  # published averages are rounded to the cent
ROUNDING_SLACK = 1e-9  # float error on an exact half-cent difference
HALT_SHARE_OF_DAYS = 0.05
DUPLICATE_KEY = (
    "session_date",
    "contract_label_raw",
    "buy_agent",
    "buy_unit",
    "buy_area",
    "sell_agent",
    "sell_unit",
    "sell_area",
    "price_eur_mwh",
    "qty_mw",
    "trade_ts_local_raw",
)


def coverage(
    index: dict[str, dict[str, Any]], complete_days: list[dt.date], start: dt.date
) -> dict[str, Any]:
    sessions = sorted(dt.date.fromisoformat(k) for k in index)
    gaps = []
    if sessions:
        expected = {
            sessions[0] + dt.timedelta(days=i) for i in range((sessions[-1] - sessions[0]).days + 1)
        }
        gaps = sorted(expected - set(sessions))
    last = complete_days[-1] if complete_days else start
    calendar = {start + dt.timedelta(days=i) for i in range((last - start).days + 1)}
    return {
        "first_session": sessions[0] if sessions else None,
        "last_session": sessions[-1] if sessions else None,
        "sessions": len(sessions),
        "missing_sessions": gaps,
        "complete_days": len(complete_days),
        "first_complete_day": complete_days[0] if complete_days else None,
        "last_complete_day": complete_days[-1] if complete_days else None,
        "missing_delivery_days": sorted(calendar - set(complete_days)),
        "all_crlf": all(entry.get("crlf", False) for entry in index.values()),
        "titles": sorted({str(entry.get("title")) for entry in index.values()}),
    }


def trade_integrity(trades: pl.LazyFrame) -> dict[str, Any]:
    blank_buy = pl.col("buy_agent").is_null() & pl.col("buy_unit").is_null()
    blank_sell = pl.col("sell_agent").is_null() & pl.col("sell_unit").is_null()
    row = (
        trades.select(
            pl.len().alias("rows"),
            pl.col("energy_mwh").sum().alias("energy_mwh"),
            (pl.col("trade_ts_utc") > pl.col("gate_closure_utc")).sum().alias("after_gate_closure"),
            (pl.col("minutes_to_gct") < 0).sum().alias("negative_minutes_to_gct"),
            pl.col("gate_closure_utc").is_null().sum().alias("no_gate_closure"),
            (blank_buy & blank_sell).sum().alias("both_sides_blank"),
            blank_buy.sum().alias("buy_side_blank"),
            blank_sell.sum().alias("sell_side_blank"),
            pl.col("side_partially_blank").sum().alias("side_partially_blank"),
            pl.col("is_self_trade").sum().alias("self_trades"),
            pl.col("is_es_pt").sum().alias("es_pt_trades"),
            (pl.col("price_eur_mwh") < 0).sum().alias("negative_price_trades"),
            (pl.col("price_eur_mwh") >= 1000).sum().alias("price_at_least_1000_trades"),
            pl.col("price_eur_mwh").min().alias("price_min_eur_mwh"),
            pl.col("price_eur_mwh").max().alias("price_max_eur_mwh"),
            pl.col("qty_mw").min().alias("qty_min_mw"),
            pl.col("qty_mw").max().alias("qty_max_mw"),
            (pl.col("qty_mw") <= 0).sum().alias("non_positive_qty"),
        )
        .collect()
        .row(0, named=True)
    )
    return dict(row)


def ts_resolution_counts(trades: pl.LazyFrame) -> pl.DataFrame:
    return trades.group_by("ts_resolution").agg(pl.len().alias("trades")).sort("trades").collect()


def ambiguous_by_day(trades: pl.LazyFrame) -> pl.DataFrame:
    return (
        trades.filter(pl.col("ts_resolution") != "unambiguous")
        .group_by("delivery_date", "ts_resolution")
        .agg(pl.len().alias("trades"))
        .sort("delivery_date", "ts_resolution")
        .collect()
    )


def products_by_month(trades: pl.LazyFrame, spec: MarketSpec) -> pl.DataFrame:
    """Trades per delivery month and product length, flagged against the spec's products."""
    per_day = (
        trades.group_by("delivery_date", "product_minutes").agg(pl.len().alias("trades")).collect()
    )
    allowed = [
        m in spec.product_minutes(day)
        for day, m in per_day.select("delivery_date", "product_minutes").iter_rows()
    ]
    return (
        per_day.with_columns(pl.Series("allowed_by_spec", allowed))
        .group_by(pl.col("delivery_date").dt.truncate("1mo").alias("month"), "product_minutes")
        .agg(pl.col("trades").sum(), pl.col("allowed_by_spec").all())
        .sort("month", "product_minutes")
    )


def identical_rows(trades: pl.LazyFrame, months: list[dt.date]) -> int:
    """Rows identical in every published field to an earlier row (kept, never dropped)."""
    total = 0
    for month in months:
        frame = (
            trades.filter(pl.col("delivery_date").dt.truncate("1mo") == month)
            .select(DUPLICATE_KEY)
            .collect()
        )
        total += frame.height - frame.n_unique()
    return total


def detect_halts(trades: pl.LazyFrame, tz: ZoneInfo) -> tuple[pl.DataFrame, int]:
    """Minute-of-day windows (local) in which trades occur on < 5% of days."""
    local = pl.col("trade_ts_utc").dt.convert_time_zone(tz.key)
    minutes = (
        trades.filter(pl.col("trade_ts_utc").is_not_null())
        .select(
            local.dt.date().alias("day"),
            (local.dt.hour().cast(pl.Int32) * 60 + local.dt.minute()).alias("minute"),
        )
        .unique()
        .collect()
    )
    n_days = minutes.get_column("day").n_unique()
    share = (
        pl.DataFrame({"minute": range(24 * 60)})
        .join(minutes.group_by("minute").agg(pl.len().alias("days")), on="minute", how="left")
        .with_columns((pl.col("days").fill_null(0) / n_days).alias("share"))
    )
    quiet = share.filter(pl.col("share") < HALT_SHARE_OF_DAYS).get_column("minute").to_list()
    windows: list[dict[str, Any]] = []
    for minute in quiet:
        if windows and windows[-1]["last_minute"] == minute - 1:
            windows[-1]["last_minute"] = minute
        else:
            windows.append({"first_minute": minute, "last_minute": minute})
    rows = []
    for window in windows:
        inside = share.filter(
            pl.col("minute").is_between(window["first_minute"], window["last_minute"])
        )
        rows.append(
            {
                "from_local": _hhmm(window["first_minute"]),
                "to_local": _hhmm(window["last_minute"] + 1),
                "minutes": window["last_minute"] - window["first_minute"] + 1,
                "max_share_of_days_with_trades": inside.get_column("share").max(),
            }
        )
    schema = {
        "from_local": pl.String,
        "to_local": pl.String,
        "minutes": pl.Int64,
        "max_share_of_days_with_trades": pl.Float64,
    }
    return pl.DataFrame(rows, schema=schema), n_days


def _hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def gate_closure_regime(trades: pl.LazyFrame) -> pl.DataFrame:
    """Per delivery month and quarter position: how close the last trade came to delivery.

    24 hourly rounds: Q1..Q4 stop at least 60/75/90/105 min before their start.
    96 quarter-hourly rounds: every quarter stops at least 60 min before its start.
    """
    contracts = (
        trades.filter(pl.col("trade_ts_utc").is_not_null() & (pl.col("product_minutes") == 15))
        .group_by("delivery_start_utc")
        .agg(pl.col("trade_ts_utc").max().alias("last_trade_utc"))
        .with_columns(
            (pl.col("delivery_start_utc").dt.minute() // 15 + 1).alias("quarter"),
            pl.col("delivery_start_utc").dt.truncate("1mo").dt.date().alias("month"),
            (
                (pl.col("delivery_start_utc") - pl.col("last_trade_utc")).dt.total_seconds() / 60.0
            ).alias("lead_min"),
        )
    )
    per_quarter = (
        contracts.group_by("month", "quarter")
        .agg(
            pl.len().alias("contracts"),
            pl.col("lead_min").min().alias("min_lead_min"),
            pl.col("lead_min").median().alias("median_lead_min"),
        )
        .sort("month", "quarter")
        .collect()
    )
    q4 = per_quarter.filter(pl.col("quarter") == 4).select(
        "month",
        pl.when(pl.col("min_lead_min") >= 100)
        .then(pl.lit("24 hourly rounds"))
        .when(pl.col("min_lead_min") < 70)
        .then(pl.lit("96 quarter-hourly rounds"))
        .otherwise(pl.lit("unclear"))
        .alias("regime"),
    )
    return per_quarter.join(q4, on="month", how="left")


def contract_opening(trades: pl.LazyFrame, tz: ZoneInfo) -> dict[str, Any]:
    """First trade per 15-minute contract, as local wall-clock time and day offset to delivery."""
    local = pl.col("first_trade_utc").dt.convert_time_zone(tz.key)
    first = (
        trades.filter(pl.col("trade_ts_utc").is_not_null() & (pl.col("product_minutes") == 15))
        .group_by("delivery_date", "delivery_start_utc")
        .agg(pl.col("trade_ts_utc").min().alias("first_trade_utc"))
        .select(
            (local.dt.date() - pl.col("delivery_date")).dt.total_days().alias("day_offset"),
            local.dt.time().alias("local_time"),
        )
        .collect()
    )
    eve = first.filter(pl.col("day_offset") == -1).get_column("local_time")
    return {
        "contracts": first.height,
        "first_trade_on_eve": eve.len(),
        "first_trade_on_delivery_day": first.filter(pl.col("day_offset") == 0).height,
        "earliest_local_time_on_eve": eve.min(),
        "median_local_time_on_eve": eve.sort().item(eve.len() // 2) if eve.len() else None,
        "earliest_day_offset": first.get_column("day_offset").min(),
    }


def day_ahead_checks(
    day_ahead: pl.DataFrame, specs: dict[str, MarketSpec], days: list[dt.date]
) -> dict[str, Any]:
    counts = day_ahead.group_by("delivery_date", "zone", "period_minutes").agg(
        pl.len().alias("periods")
    )
    bad = []
    for day, zone, minutes, periods in counts.iter_rows():
        expected = periods_in_day(day, specs[zone].tz, minutes)
        if periods != expected:
            bad.append(
                {"delivery_date": day, "zone": zone, "periods": periods, "expected": expected}
            )
    present = set(day_ahead.get_column("delivery_date").unique().to_list())
    by_count = (
        counts.filter(pl.col("zone") == "ES")
        .group_by("period_minutes", "periods")
        .agg(pl.len().alias("days"))
        .sort("period_minutes", "periods")
    )
    wide = day_ahead.pivot(
        on="zone", index=["delivery_date", "delivery_start_utc"], values="price_eur_mwh"
    )
    split = wide.filter((pl.col("ES") - pl.col("PT")).abs() > 0.005)
    later: list[str] = []
    if "source_file" in day_ahead.columns:
        later = sorted(
            day_ahead.filter(~pl.col("source_file").str.ends_with(".1"))
            .get_column("source_file")
            .unique()
            .to_list()
        )
    return {
        "missing_days": sorted(set(days) - present),
        "later_versions": later,
        "period_count_mismatches": bad,
        "periods_per_day": by_count,
        "split_periods": split.height,
        "split_days": split.get_column("delivery_date").n_unique(),
        "first_quarter_hour_day": day_ahead.filter(pl.col("period_minutes") == 15)
        .get_column("delivery_date")
        .min(),
    }


def column_order_evidence(day_ahead: pl.DataFrame, cont: pl.DataFrame) -> pl.DataFrame:
    """Do OMIE's continuous ES and PT averages split the same way as the day-ahead columns?

    On quarter-hours where the day-ahead 'ES' and 'PT' columns differ by more than 1 EUR/MWh
    and both continuous averages are published, count how often the continuous ES-PT spread
    has the same sign as the day-ahead ES-PT spread. Swapped columns would push the share
    well below one half.
    """
    da = day_ahead.pivot(
        on="zone", index=["delivery_start_utc", "delivery_date"], values="price_eur_mwh"
    ).sort("delivery_start_utc")
    published = cont.filter((pl.col("avg_es_eur_mwh") != 0) & (pl.col("avg_pt_eur_mwh") != 0))
    joined = (
        published.sort("delivery_start_utc")
        .join_asof(da.drop("delivery_date"), on="delivery_start_utc", strategy="backward")
        .filter((pl.col("ES") - pl.col("PT")).abs() > 1.0)
    )
    same_sign = (pl.col("avg_es_eur_mwh") - pl.col("avg_pt_eur_mwh")).sign() == (
        pl.col("ES") - pl.col("PT")
    ).sign()
    return joined.select(
        pl.len().alias("split_quarter_hours"),
        pl.col("delivery_date").n_unique().alias("days"),
        same_sign.mean().alias("share_same_sign"),
        pl.corr(
            pl.col("avg_es_eur_mwh") - pl.col("avg_pt_eur_mwh"), pl.col("ES") - pl.col("PT")
        ).alias("spread_correlation"),
        (pl.col("avg_es_eur_mwh") - pl.col("ES")).abs().median().alias("median_es_avg_vs_es_col"),
        (pl.col("avg_es_eur_mwh") - pl.col("PT")).abs().median().alias("median_es_avg_vs_pt_col"),
        (pl.col("avg_pt_eur_mwh") - pl.col("PT")).abs().median().alias("median_pt_avg_vs_pt_col"),
        (pl.col("avg_pt_eur_mwh") - pl.col("ES")).abs().median().alias("median_pt_avg_vs_es_col"),
    )


def auction_checks(
    auctions: pl.DataFrame, files: pl.DataFrame, specs: dict[str, MarketSpec]
) -> pl.DataFrame:
    """Per auction: files, empty files, rows dated off the file name, and the local hours
    covered (IDA3 should start at 12:00 local on every day, DST days included)."""
    tz = specs["ES"].tz

    def local(column: str) -> pl.Expr:
        return pl.col(column).dt.convert_time_zone(tz.key).dt.time()

    per_day = (
        auctions.filter(pl.col("zone") == "ES")
        .group_by("auction", "delivery_date", "period_minutes")
        .agg(
            pl.len().alias("periods"),
            local("delivery_start_utc").min().alias("first_start"),
            pl.col("delivery_end_utc").max().alias("last_end_utc"),
        )
        .with_columns(local("last_end_utc").alias("last_end"))
    )
    full = [
        periods == periods_in_day(day, tz, minutes)
        for day, minutes, periods in per_day.select(
            "delivery_date", "period_minutes", "periods"
        ).iter_rows()
    ]
    per_day = per_day.with_columns(pl.Series("full_day", full))
    summary = per_day.group_by("auction").agg(
        pl.len().alias("days_with_prices"),
        pl.col("full_day").sum().alias("full_days"),
        pl.col("first_start").min().alias("earliest_first_start_local"),
        pl.col("first_start").max().alias("latest_first_start_local"),
        pl.col("last_end").min().alias("earliest_last_end_local"),
    )
    counts = files.group_by("auction").agg(
        pl.len().alias("files"),
        pl.col("empty").sum().alias("empty_files"),
        pl.col("rows_off_file_date").sum().alias("rows_dated_off_file_name"),
    )
    return counts.join(summary, on="auction", how="left").sort("auction")


def reconcile_published(
    trades: pl.LazyFrame, cont: pl.DataFrame, zone: str
) -> tuple[dict[str, Any], pl.DataFrame]:
    """VWAP/max/min of trades with a leg in `zone` against OMIE's precios_pibcic, all days.

    Returns a summary and the failing periods grouped by delivery day. A period fails when
    |VWAP - Medio| exceeds the half-cent rounding of the published value, or when the
    highest or lowest trade price differs from Máximo or Mínimo.
    """
    z = zone.lower()
    mine = (
        trades.filter((pl.col("buy_area") == zone) | (pl.col("sell_area") == zone))
        .group_by("delivery_start_utc")
        .agg(
            ((pl.col("price_eur_mwh") * pl.col("qty_mw")).sum() / pl.col("qty_mw").sum()).alias(
                "vwap"
            ),
            pl.col("price_eur_mwh").max().alias("high"),
            pl.col("price_eur_mwh").min().alias("low"),
            pl.len().alias("trades"),
        )
        .collect()
    )
    published = cont.select(
        "delivery_date",
        "period",
        "delivery_start_utc",
        pl.col(f"avg_{z}_eur_mwh").alias("avg"),
        pl.col(f"max_{z}_eur_mwh").alias("max"),
        pl.col(f"min_{z}_eur_mwh").alias("min"),
    )
    joined = published.join(mine, on="delivery_start_utc", how="left")
    published_zero = (pl.col("avg") == 0) & (pl.col("max") == 0) & (pl.col("min") == 0)
    traded = joined.filter(pl.col("vwap").is_not_null()).with_columns(
        (pl.col("vwap") - pl.col("avg")).abs().alias("abs_diff"),
        (pl.col("high") != pl.col("max")).alias("high_mismatch"),
        (pl.col("low") != pl.col("min")).alias("low_mismatch"),
    )
    failing = traded.filter(
        (pl.col("abs_diff") > VWAP_TOLERANCE_EUR_MWH + ROUNDING_SLACK)
        | pl.col("high_mismatch")
        | pl.col("low_mismatch")
    )
    by_day = (
        failing.group_by("delivery_date")
        .agg(
            pl.len().alias("failing_periods"),
            pl.col("period").min().alias("first_period"),
            pl.col("period").max().alias("last_period"),
            pl.col("trades").sum().alias("trades"),
            pl.col("abs_diff").max().alias("max_abs_vwap_diff"),
            pl.col("high_mismatch").sum().alias("high_mismatches"),
            pl.col("low_mismatch").sum().alias("low_mismatches"),
            (pl.col("high") > pl.col("max")).sum().alias("high_above_published"),
            (pl.col("low") < pl.col("min")).sum().alias("low_below_published"),
        )
        .sort("delivery_date")
        .with_columns(pl.lit(zone).alias("zone"))
    )
    summary = {
        "zone": zone,
        "days": joined.get_column("delivery_date").n_unique(),
        "periods": joined.height,
        "traded_periods": traded.height,
        "failing_periods": failing.height,
        "failing_days": by_day.height,
        "max_abs_vwap_diff": traded.get_column("abs_diff").max(),
        "untraded_published_nonzero": joined.filter(
            pl.col("vwap").is_null() & ~published_zero
        ).height,
        "traded_published_zero": traded.filter(published_zero).height,
    }
    return summary, by_day


def trades_in_halts(trades: pl.LazyFrame, spec: MarketSpec) -> pl.DataFrame:
    """Trades stamped inside a configured continuous-market halt, by local trading day."""
    local = pl.col("trade_ts_utc").dt.convert_time_zone(spec.tz.key)
    stamped = trades.filter(pl.col("trade_ts_utc").is_not_null()).select(
        local.dt.date().alias("trading_day"), local.dt.time().alias("local_time")
    )
    frames = []
    for halt in spec.auction_halts:
        if not halt.halts_continuous:
            continue
        in_force = pl.col("trading_day") >= halt.effective_from
        if halt.effective_to is not None:
            in_force &= pl.col("trading_day") <= halt.effective_to
        frames.append(
            stamped.filter(
                in_force
                & (pl.col("local_time") >= halt.start_local)
                & (pl.col("local_time") < halt.end_local)
            )
            .group_by("trading_day")
            .agg(pl.len().alias("trades"))
            .with_columns(pl.lit(halt.name).alias("halt"))
        )
    schema = {"trading_day": pl.Date, "halt": pl.String, "trades": pl.UInt32}
    if not frames:
        return pl.DataFrame(schema=schema)
    return pl.concat(frames).collect().select(list(schema)).sort("trading_day", "halt")


def session_structure(trades: pl.LazyFrame, tz: ZoneInfo, months: list[dt.date]) -> dict[str, Any]:
    """What a session file holds (SPEC 2.2): delivery offsets, time span and row order.

    The span is wall-clock hours from local midnight of the session date, so DST days do not
    shift it.
    """
    wall = pl.col("trade_ts_utc").dt.convert_time_zone(tz.key).dt.replace_time_zone(None)
    session_midnight = pl.col("session_date").cast(pl.Datetime("us"))
    offsets = (
        trades.group_by(
            (pl.col("delivery_date") - pl.col("session_date")).dt.total_days().alias("d")
        )
        .agg(pl.len().alias("trades"))
        .sort("d")
        .collect()
    )
    span = (
        trades.filter(pl.col("trade_ts_utc").is_not_null())
        .group_by("session_date")
        .agg(
            ((wall.min() - session_midnight.first()).dt.total_seconds() / 3600).alias("first_h"),
            ((wall.max() - session_midnight.first()).dt.total_seconds() / 3600).alias("last_h"),
        )
        .collect()
    )
    out_of_order = 0
    worst_jump_h = 0.0
    stamped = 0
    for month in months:
        frame = (
            trades.filter(
                (pl.col("session_date").dt.truncate("1mo") == month)
                & pl.col("trade_ts_utc").is_not_null()
            )
            .select("session_date", "line_no", "trade_ts_utc")
            .sort("session_date", "line_no")
            .with_columns(pl.col("trade_ts_utc").diff().over("session_date").alias("step"))
            .select(
                pl.len().alias("rows"),
                (pl.col("step") < pl.duration(seconds=0)).sum().alias("backward"),
                (-pl.col("step").min().dt.total_seconds() / 3600).alias("worst_h"),
            )
            .collect()
            .row(0, named=True)
        )
        stamped += frame["rows"]
        out_of_order += frame["backward"] or 0
        worst_jump_h = max(worst_jump_h, frame["worst_h"] or 0.0)
    midnight = (
        trades.select((pl.col("trade_ts_local_raw").str.len_chars() == 10).sum()).collect().item()
    )
    return {
        "delivery_offsets": offsets,
        "earliest_trade_h_from_session_midnight": span.get_column("first_h").min(),
        "latest_trade_h_from_session_midnight": span.get_column("last_h").max(),
        "median_first_trade_h": span.get_column("first_h").median(),
        "median_last_trade_h": span.get_column("last_h").median(),
        "rows_earlier_than_previous_row": out_of_order,
        "rows_checked_for_order": stamped,
        "largest_backward_jump_h": worst_jump_h,
        "midnight_stamps_without_time": int(midnight),
    }


def contracts_per_day(trades: pl.LazyFrame, tz: ZoneInfo) -> pl.DataFrame:
    """Distinct 15-minute contracts traded per delivery day against the 92/96/100 calendar."""
    per_day = (
        trades.filter(pl.col("product_minutes") == 15)
        .group_by("delivery_date")
        .agg(pl.col("delivery_start_utc").n_unique().alias("contracts"))
        .collect()
    )
    expected = [periods_in_day(d, tz, 15) for d in per_day.get_column("delivery_date")]
    return (
        per_day.with_columns(pl.Series("calendar_periods", expected, dtype=pl.UInt32))
        .group_by("calendar_periods", "contracts")
        .agg(pl.len().alias("days"), pl.col("delivery_date").min().alias("first_day"))
        .sort("calendar_periods", "contracts")
    )


def halt_exceptions_with_auctions(
    exceptions: pl.DataFrame, auction_files: pl.DataFrame, spec: MarketSpec
) -> pl.DataFrame:
    """Attach the matching auction file (held that day) and whether it produced a result."""
    offsets = pl.DataFrame(
        {
            "halt": [h.name for h in spec.auction_halts],
            "delivery_day_offset": [h.delivery_day_offset for h in spec.auction_halts],
        }
    )
    files = auction_files.select(
        pl.col("auction").alias("halt"),
        pl.col("file_date").alias("auction_delivery_day"),
        pl.col("file"),
        pl.col("empty").alias("auction_file_empty"),
    )
    return (
        exceptions.join(offsets, on="halt", how="left")
        .with_columns(
            (pl.col("trading_day") + pl.duration(days=pl.col("delivery_day_offset"))).alias(
                "auction_delivery_day"
            )
        )
        .join(files, on=["halt", "auction_delivery_day"], how="left")
        .drop("delivery_day_offset")
    )


def missing_session_context(
    trades: pl.LazyFrame, missing: list[dt.date], tz: ZoneInfo
) -> pl.DataFrame:
    """For each missing session S: what the store holds for delivery on S-1, S and S+1."""
    rows = []
    for session in missing:
        for offset in (-1, 0, 1):
            day = session + dt.timedelta(days=offset)
            frame = (
                trades.filter(pl.col("delivery_date") == day)
                .select(
                    pl.len().alias("trades"),
                    pl.col("session_date").unique().sort().implode().alias("sessions"),
                    pl.col("trade_ts_utc").max().dt.convert_time_zone(tz.key).alias("last"),
                )
                .collect()
                .row(0, named=True)
            )
            rows.append(
                {
                    "missing_session": session,
                    "delivery_date": day,
                    "trades": frame["trades"],
                    "from_sessions": ", ".join(d.isoformat() for d in frame["sessions"]),
                    "last_trade_local": frame["last"].replace(tzinfo=None)
                    if frame["last"] is not None
                    else None,
                }
            )
    return pl.DataFrame(rows)


def missing_auction_files(files: pl.DataFrame, days: list[dt.date]) -> list[str]:
    """Auction files (delivery day x IDA1-3) absent for delivery days in the window."""
    present = set(files.select("file_date", "auction").iter_rows())
    return [
        f"{day} {auction}"
        for day in days
        for auction in ("IDA1", "IDA2", "IDA3")
        if (day, auction) not in present
    ]
