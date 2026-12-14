"""EPEX SPOT continuous trades -> canonical schema (SPEC 3.1).

Field mapping from EPEX SPOT's public *sFTP server file specifications* (March 2026 release,
section 2.4.3, file Continuous_Trades-MA-yyyymmdd-yyyymmddThhmmsssssZ.csv). The files are sold
by subscription. This repository holds no EPEX data, and the adapter runs on a synthetic
fixture only.

* The file has one row per trade leg (Side BUY or SELL). The two legs of a trade share a
  TradeId. A leg whose counterparty is outside the file (another market area or another NEMO)
  appears alone.
* All timestamps are UTC (DeliveryStart, DeliveryEnd, ExecutionTime), so no DST fold has to be
  resolved: ts_ambiguous is always False.
* "All volumes are in MWh", so the power of a trade is Volume divided by the product length.
* No agent or unit is published: those columns are null.
* Scope, which sets the gate closure, comes from the legs' delivery areas: both legs in one
  control area -> control_area. Both in the zone -> intrazonal. A lone leg cannot say whether
  the trade crossed a border or another NEMO's book: is_cross_border is null and the
  intrazonal deadline, the later of the two possible ones, is used.
"""

import io
import zipfile
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from gateclosure.gates import spec_gate_closure_expr
from gateclosure.schema import CANONICAL_TRADES, conform
from gateclosure.spec import MarketSpec, Scope
from gateclosure.timeutil import TS_DTYPE, local_date_expr

COLUMNS: dict[str, pl.DataType] = {
    "TradeId": pl.Int64(),
    "RemoteTradeId": pl.Int64(),
    "Side": pl.String(),
    "Product": pl.String(),
    "DeliveryStart": pl.String(),
    "DeliveryEnd": pl.String(),
    "ExecutionTime": pl.String(),
    "DeliveryArea": pl.String(),
    "TradePhase": pl.String(),
    "UserDefinedBlock": pl.String(),
    "SelfTrade": pl.String(),
    "Price": pl.Float64(),
    "Currency": pl.String(),
    "Volume": pl.Float64(),
    "VolumeUnit": pl.String(),
    "OrderId": pl.Int64(),
}
# SelfTrade has three states in EPEX's specification (yes, no, not determinable) but no
# published codes: these are read as yes/no, anything else as not determinable.
YES = ("Y", "YES", "TRUE", "1")
NO = ("N", "NO", "FALSE", "0")
BLOCK_FLAGS = ("Y", "N")


class EpexFileError(ValueError):
    """The file does not match the published specification."""


def read_continuous_trades(path: Path) -> pl.DataFrame:
    """Read one Continuous_Trades file (.csv, or the .zip it is delivered in)."""
    raw = path.read_bytes()
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
            if len(names) != 1:
                raise EpexFileError(f"{path.name}: expected one csv, found {names}")
            raw = archive.read(names[0])
    text = raw.decode("utf-8-sig")
    first, _, body = text.partition("\n")
    if not first.startswith("# Continuous Trades"):
        raise EpexFileError(f"{path.name}: first line is not the file header")
    frame = pl.read_csv(io.StringIO(body), schema_overrides=COLUMNS)
    missing = [c for c in COLUMNS if c not in frame.columns]
    if missing:
        raise EpexFileError(f"{path.name}: missing columns {missing}")
    return frame.select(list(COLUMNS)).with_row_index("line_no", offset=3)


def _utc(column: str) -> pl.Expr:
    return (
        pl.col(column)
        .str.replace(r"Z$", "")
        .str.to_datetime("%Y-%m-%dT%H:%M:%S%.f", time_unit="us", strict=True)
        .dt.replace_time_zone("UTC")
    )


def _flag(column: str) -> pl.Expr:
    value = pl.col(column).str.to_uppercase()
    return pl.when(value.is_in(YES)).then(True).when(value.is_in(NO)).then(False)


class EpexTradesAdapter:
    venue = "EPEX"

    def __init__(self, spec: MarketSpec) -> None:
        if spec.venue != self.venue:
            raise ValueError(f"{spec.zone} is not an EPEX zone")
        if not spec.control_areas:
            raise ValueError(f"{spec.zone}: control_areas are needed to map DeliveryArea")
        self._spec = spec

    def _check(self, legs: pl.DataFrame) -> None:
        bad = {
            "Side": set(legs.get_column("Side").unique().to_list()) - {"BUY", "SELL"},
            "Currency": set(legs.get_column("Currency").unique().to_list()) - {"EUR"},
            "VolumeUnit": set(legs.get_column("VolumeUnit").unique().to_list()) - {"MWH"},
            "DeliveryArea": set(legs.get_column("DeliveryArea").unique().to_list())
            - set(self._spec.control_areas),
            # Y or N, as EPEX specifies the column in its historical orders file.
            "UserDefinedBlock": set(legs.get_column("UserDefinedBlock").unique().to_list())
            - set(BLOCK_FLAGS),
        }
        found = {k: sorted(map(str, v)) for k, v in bad.items() if v}
        if found:
            raise EpexFileError(f"values outside the specification or config: {found}")
        doubled = legs.group_by("TradeId", "Side").len().filter(pl.col("len") > 1)
        if doubled.height:
            raise EpexFileError(f"{doubled.height} trade ids carry the same side twice")

    def _pair(self, legs: pl.DataFrame) -> pl.DataFrame:
        """One row per TradeId with its BUY and SELL legs side by side."""
        keep = ["TradeId", "DeliveryArea", "Price", "Volume", "line_no"]
        common = [
            "TradeId",
            "RemoteTradeId",
            "Product",
            "DeliveryStart",
            "DeliveryEnd",
            "ExecutionTime",
            "TradePhase",
            "UserDefinedBlock",
            "SelfTrade",
        ]
        buy = legs.filter(pl.col("Side") == "BUY").select(keep).rename(lambda c: f"buy_{c}")
        sell = legs.filter(pl.col("Side") == "SELL").select(keep).rename(lambda c: f"sell_{c}")
        heads = legs.sort("line_no").unique("TradeId", keep="first").select(common)
        paired = heads.join(buy, left_on="TradeId", right_on="buy_TradeId", how="left").join(
            sell, left_on="TradeId", right_on="sell_TradeId", how="left"
        )
        both = paired.filter(pl.col("buy_Price").is_not_null() & pl.col("sell_Price").is_not_null())
        disagree = both.filter(
            (pl.col("buy_Price") != pl.col("sell_Price"))
            | (pl.col("buy_Volume") != pl.col("sell_Volume"))
        )
        if disagree.height:
            raise EpexFileError(f"{disagree.height} trades whose legs disagree on price or volume")
        static = legs.group_by("TradeId").agg(
            pl.col(c).n_unique().alias(c) for c in ("Product", "DeliveryStart", "ExecutionTime")
        )
        if static.filter(pl.any_horizontal(pl.exclude("TradeId") > 1)).height:
            raise EpexFileError("legs of one trade disagree on product, delivery or time")
        return paired

    def to_canonical(self, legs: pl.DataFrame) -> pl.DataFrame:
        self._check(legs)
        spec = self._spec
        tz = ZoneInfo(spec.timezone)
        frame = self._pair(legs)
        hours = pl.col("product_minutes").cast(pl.Float64) / 60.0
        both = pl.col("buy_area").is_not_null() & pl.col("sell_area").is_not_null()
        frame = (
            frame.with_columns(
                pl.format("{}:{}", pl.lit(self.venue), pl.col("TradeId")).alias("trade_id"),
                pl.lit(self.venue).alias("venue"),
                pl.min_horizontal("buy_line_no", "sell_line_no").cast(pl.Int32).alias("line_no"),
                _utc("DeliveryStart").cast(TS_DTYPE).alias("delivery_start_utc"),
                _utc("DeliveryEnd").cast(TS_DTYPE).alias("delivery_end_utc"),
                _utc("ExecutionTime").cast(TS_DTYPE).alias("trade_ts_utc"),
                pl.col("ExecutionTime").alias("trade_ts_local_raw"),
                pl.col("Product").alias("contract_label_raw"),
                pl.coalesce("buy_Price", "sell_Price").alias("price_eur_mwh"),
                pl.coalesce("buy_Volume", "sell_Volume").alias("energy_mwh"),
                pl.col("buy_DeliveryArea").alias("buy_area"),
                pl.col("sell_DeliveryArea").alias("sell_area"),
                _flag("SelfTrade").alias("is_self_trade"),
                (pl.col("UserDefinedBlock") == "Y").alias("_block"),
            )
            .with_columns(
                local_date_expr("delivery_start_utc", tz).alias("delivery_date"),
                (pl.col("delivery_end_utc") - pl.col("delivery_start_utc"))
                .dt.total_minutes()
                .cast(pl.Int16)
                .alias("product_minutes"),
            )
            .with_columns(
                pl.col("delivery_date").alias("session_date"),
                (pl.col("energy_mwh") / hours).alias("qty_mw"),
                pl.when(both).then(False).otherwise(None).alias("is_cross_border"),
                pl.lit(None, dtype=pl.String).alias("xb_direction"),
                pl.lit(False).alias("is_es_pt"),
                pl.lit(False).alias("side_partially_blank"),
                pl.lit(False).alias("ts_ambiguous"),
                pl.lit("unambiguous").alias("ts_resolution"),
                pl.when(both & (pl.col("buy_area") == pl.col("sell_area")))
                .then(pl.lit(Scope.CONTROL_AREA.value))
                .otherwise(pl.lit(Scope.INTRAZONAL.value))
                .alias("scope"),
                *(
                    pl.lit(None, dtype=pl.String).alias(c)
                    for c in ("buy_agent", "buy_unit", "sell_agent", "sell_unit")
                ),
            )
        )
        self._check_products(frame)
        frame = frame.with_columns(spec_gate_closure_expr(spec).alias("gate_closure_utc"))
        frame = frame.with_columns(
            (
                (pl.col("gate_closure_utc") - pl.col("trade_ts_utc")).dt.total_milliseconds()
                / 60_000.0
            ).alias("minutes_to_gct")
        )
        return conform(
            frame.sort("delivery_start_utc", "trade_ts_utc", "trade_id"), CANONICAL_TRADES
        )

    def _check_products(self, frame: pl.DataFrame) -> None:
        """Single products must have a configured length. Blocks a whole number of legs."""
        rows = frame.select("delivery_date", "product_minutes", "_block").unique().iter_rows()
        unknown = []
        for day, minutes, block in rows:
            if block:
                legs = self._spec.block_leg_minutes(day)
                ok = any(minutes % leg == 0 for leg in legs)
            else:
                ok = minutes in self._spec.product_minutes(day)
            if not ok:
                unknown.append((day, minutes, "block" if block else "single"))
        if unknown:
            raise EpexFileError(f"products not configured for {self._spec.zone}: {unknown}")
