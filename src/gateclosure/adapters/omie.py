"""OMIE trades -> canonical schema.

* Contract labels are local market time; a trailing A/B marks the first/second occurrence of
  the repeated autumn hour. Delivery start and end are converted to UTC from the label.
* Trade timestamps are local with no fold marker. Inside the repeated hour both folds are
  tried; a fold is feasible if contract_open <= ts <= gate_closure (SPEC 3.3). One feasible
  fold resolves the timestamp; two leave it null with ts_ambiguous = True.
* Gate closure comes from the MarketSpec rule in force for the delivery date and the trade's
  scope (cross-zonal if one side is blank or the legs are in different zones).
* A blank side (agent, unit and zone all empty) is read as a foreign SIDC counterparty. This
  cross-border reading is a hypothesis (SPEC 2.2): seen from Iberia, a blank buyer means an
  export and a blank seller an import.
"""

from collections.abc import Mapping
from typing import Literal
from zoneinfo import ZoneInfo

import polars as pl

from gateclosure.schema import CANONICAL_TRADES, conform
from gateclosure.spec import GateClosureKind, GateClosureRule, MarketSpec, Scope
from gateclosure.timeutil import local_date_expr, midnight_utc_expr

LABEL_PATTERN = r"^(\d{8}) (\d{2}:\d{2})([AB]?)-(\d{8}) (\d{2}:\d{2})([AB]?)$"
_LABEL_PARTS = ("start_day", "start_hm", "start_fold", "end_day", "end_hm", "end_fold")


class UnknownAreaError(ValueError):
    """An EIC code in the trades file is not configured for this venue."""


def _fold_policy(fold: str) -> pl.Expr:
    return (
        pl.when(pl.col(fold) == "A")
        .then(pl.lit("earliest"))
        .when(pl.col(fold) == "B")
        .then(pl.lit("latest"))
        .otherwise(pl.lit("raise"))
    )


def _label_to_utc(day: str, hm: str, fold: str, tz: str) -> pl.Expr:
    naive = (pl.col(day) + " " + pl.col(hm)).str.to_datetime("%Y%m%d %H:%M", strict=True)
    return naive.dt.replace_time_zone(
        tz, ambiguous=_fold_policy(fold), non_existent="raise"
    ).dt.convert_time_zone("UTC")


def gate_closure_expr(rule: GateClosureRule, tz: str) -> pl.Expr:
    """Gate closure for products of `rule`, from delivery_start_utc and delivery_date."""
    offset = pl.duration(minutes=rule.offset_minutes)
    if rule.kind == GateClosureKind.PER_PRODUCT:
        return pl.col("delivery_start_utc") - offset
    midnight = midnight_utc_expr(pl.col("delivery_date"), ZoneInfo(tz))
    minutes_into_day = (pl.col("delivery_start_utc") - midnight).dt.total_minutes()
    hour_start = midnight + pl.duration(minutes=(minutes_into_day // 60) * 60)
    return hour_start - offset


def spec_gate_closure_expr(spec: MarketSpec) -> pl.Expr:
    """Gate closure under `spec` for each row's delivery_date and scope (null if no rule)."""
    expr: pl.Expr = pl.lit(None, dtype=pl.Datetime("us", "UTC"))
    for rule in reversed(spec.gate_closure):
        in_force = pl.col("delivery_date") >= rule.effective_from
        if rule.effective_to is not None:
            in_force &= pl.col("delivery_date") <= rule.effective_to
        in_scope = pl.col("scope").is_in([s.value for s in rule.scopes])
        expr = (
            pl.when(in_force & in_scope)
            .then(gate_closure_expr(rule, spec.timezone))
            .otherwise(expr)
        )
    return expr


class OmieTradesAdapter:
    venue = "OMIE"

    def __init__(
        self, specs: Mapping[str, MarketSpec], *, quantity_unit: Literal["MW", "MWh"]
    ) -> None:
        if not specs:
            raise ValueError("no market specs for OMIE")
        first = next(iter(specs.values()))
        for spec in specs.values():
            if spec.timezone != first.timezone or spec.contract_opening != first.contract_opening:
                raise ValueError("OMIE zones must share market time and the contract opening rule")
        self._specs = dict(specs)
        self._tz = first.timezone
        self._opening = first.contract_opening
        self._eic_to_zone = {spec.eic: spec.zone for spec in specs.values()}
        self._quantity_unit = quantity_unit

    def _check_areas(self, parsed: pl.DataFrame) -> None:
        seen = set(parsed.get_column("buy_eic").drop_nulls().unique().to_list())
        seen |= set(parsed.get_column("sell_eic").drop_nulls().unique().to_list())
        unknown = sorted(seen - set(self._eic_to_zone))
        if unknown:
            raise UnknownAreaError(f"EIC codes not configured in config/markets: {unknown}")

    def _area(self, eic_col: str) -> pl.Expr:
        return pl.col(eic_col).replace_strict(
            self._eic_to_zone, default=None, return_dtype=pl.String
        )

    def _gate_closure(self) -> pl.Expr:
        """Gate closure of the zone(s) on each leg; the earlier one binds."""
        per_leg = [
            pl.when(pl.col(side) == zone).then(spec_gate_closure_expr(spec))
            for side in ("buy_area", "sell_area")
            for zone, spec in self._specs.items()
        ]
        return pl.min_horizontal(per_leg)

    def _contract_open(self) -> pl.Expr:
        opening = self._opening
        naive = pl.col("delivery_date").dt.offset_by(f"{opening.day_offset}d").cast(
            pl.Datetime("us")
        ) + pl.duration(hours=opening.local_time.hour, minutes=opening.local_time.minute)
        return naive.dt.replace_time_zone(
            self._tz, ambiguous="earliest", non_existent="raise"
        ).dt.convert_time_zone("UTC")

    def to_canonical(self, parsed: pl.DataFrame) -> pl.DataFrame:
        self._check_areas(parsed)
        tz = self._tz
        labels = pl.col("contract_label_raw").str.extract_groups(LABEL_PATTERN)
        ts_text = (
            pl.when(pl.col("trade_ts_local_raw").str.len_chars() == 10)
            .then(pl.col("trade_ts_local_raw") + " 00:00:00")
            .otherwise(pl.col("trade_ts_local_raw"))
        )
        ts_naive = ts_text.str.to_datetime("%d/%m/%Y %H:%M:%S", strict=True)

        def side_blank(side: str) -> pl.Expr:
            cols = (f"{side}_agent", f"{side}_unit", f"{side}_eic")
            return pl.all_horizontal(pl.col(c).is_null() for c in cols)

        def side_partial(side: str) -> pl.Expr:
            cols = (f"{side}_agent", f"{side}_unit", f"{side}_eic")
            nulls = pl.sum_horizontal(pl.col(c).is_null().cast(pl.Int8) for c in cols)
            return (nulls > 0) & (nulls < len(cols))

        frame = (
            parsed.with_columns(labels.struct.rename_fields(list(_LABEL_PARTS)).alias("lbl"))
            .unnest("lbl")
            .with_columns(
                _label_to_utc("start_day", "start_hm", "start_fold", tz).alias(
                    "delivery_start_utc"
                ),
                _label_to_utc("end_day", "end_hm", "end_fold", tz).alias("delivery_end_utc"),
                ts_naive.dt.replace_time_zone(tz, ambiguous="earliest", non_existent="null")
                .dt.convert_time_zone("UTC")
                .alias("_ts_fold0"),
                ts_naive.dt.replace_time_zone(tz, ambiguous="latest", non_existent="null")
                .dt.convert_time_zone("UTC")
                .alias("_ts_fold1"),
                self._area("buy_eic").alias("buy_area"),
                self._area("sell_eic").alias("sell_area"),
                side_blank("buy").alias("_buy_blank"),
                side_blank("sell").alias("_sell_blank"),
                (side_partial("buy") | side_partial("sell")).alias("side_partially_blank"),
            )
            .with_columns(
                local_date_expr("delivery_start_utc", ZoneInfo(tz)).alias("delivery_date"),
                (pl.col("delivery_end_utc") - pl.col("delivery_start_utc"))
                .dt.total_minutes()
                .cast(pl.Int16)
                .alias("product_minutes"),
                (pl.col("_buy_blank") ^ pl.col("_sell_blank")).alias("is_cross_border"),
                pl.when(pl.col("_buy_blank") & ~pl.col("_sell_blank"))
                .then(pl.lit("export"))
                .when(pl.col("_sell_blank") & ~pl.col("_buy_blank"))
                .then(pl.lit("import"))
                .otherwise(None)
                .alias("xb_direction"),
                (
                    pl.col("buy_area").is_not_null()
                    & pl.col("sell_area").is_not_null()
                    & (pl.col("buy_area") != pl.col("sell_area"))
                ).alias("is_es_pt"),
                (pl.col("buy_agent") == pl.col("sell_agent"))
                .fill_null(False)
                .alias("is_self_trade"),
            )
            .with_columns(
                pl.when(pl.col("is_cross_border") | pl.col("is_es_pt"))
                .then(pl.lit(Scope.CROSS_ZONAL.value))
                .otherwise(pl.lit(Scope.INTRAZONAL.value))
                .alias("scope"),
            )
            .with_columns(
                self._gate_closure().alias("gate_closure_utc"),
                self._contract_open().alias("_contract_open_utc"),
            )
        )

        def feasible(ts: str) -> pl.Expr:
            return (pl.col(ts) >= pl.col("_contract_open_utc")) & (
                pl.col(ts) <= pl.col("gate_closure_utc")
            )

        resolution = (
            pl.when(pl.col("_ts_fold0").is_null() | pl.col("_ts_fold1").is_null())
            .then(pl.lit("nonexistent"))
            .when(pl.col("_ts_fold0") == pl.col("_ts_fold1"))
            .then(pl.lit("unambiguous"))
            .when(feasible("_ts_fold0") & ~feasible("_ts_fold1"))
            .then(pl.lit("fold0"))
            .when(~feasible("_ts_fold0") & feasible("_ts_fold1"))
            .then(pl.lit("fold1"))
            .when(feasible("_ts_fold0") & feasible("_ts_fold1"))
            .then(pl.lit("ambiguous"))
            .otherwise(pl.lit("infeasible"))
        )
        frame = frame.with_columns(resolution.alias("ts_resolution")).with_columns(
            pl.when(pl.col("ts_resolution").is_in(["unambiguous", "fold0"]))
            .then(pl.col("_ts_fold0"))
            .when(pl.col("ts_resolution") == "fold1")
            .then(pl.col("_ts_fold1"))
            .otherwise(None)
            .alias("trade_ts_utc"),
            pl.col("ts_resolution").is_in(["ambiguous", "infeasible"]).alias("ts_ambiguous"),
        )
        hours = pl.col("product_minutes").cast(pl.Float64) / 60.0
        if self._quantity_unit == "MW":
            qty_mw, energy = pl.col("cantidad"), pl.col("cantidad") * hours
        else:
            qty_mw, energy = pl.col("cantidad") / hours, pl.col("cantidad")
        frame = frame.with_columns(
            pl.lit(self.venue).alias("venue"),
            qty_mw.alias("qty_mw"),
            energy.alias("energy_mwh"),
            (
                (pl.col("gate_closure_utc") - pl.col("trade_ts_utc")).dt.total_milliseconds()
                / 60_000.0
            ).alias("minutes_to_gct"),
        )
        return conform(frame, CANONICAL_TRADES)
