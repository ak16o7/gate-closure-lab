"""Canonical schemas (SPEC 3.1). Units are in column names; timestamps are UTC."""

import polars as pl

from gateclosure.timeutil import TS_DTYPE

TS_RESOLUTIONS = ("unambiguous", "fold0", "fold1", "ambiguous", "infeasible", "nonexistent")

CANONICAL_TRADES: dict[str, pl.DataType] = {
    "trade_id": pl.String(),
    "venue": pl.String(),
    "session_date": pl.Date(),
    "line_no": pl.Int32(),
    "delivery_date": pl.Date(),
    "delivery_start_utc": TS_DTYPE,
    "delivery_end_utc": TS_DTYPE,
    "product_minutes": pl.Int16(),
    "contract_label_raw": pl.String(),
    "trade_ts_utc": TS_DTYPE,
    "trade_ts_local_raw": pl.String(),
    "ts_ambiguous": pl.Boolean(),
    "ts_resolution": pl.String(),
    "price_eur_mwh": pl.Float64(),
    "qty_mw": pl.Float64(),
    "energy_mwh": pl.Float64(),
    "buy_area": pl.String(),
    "sell_area": pl.String(),
    "buy_agent": pl.String(),
    "buy_unit": pl.String(),
    "sell_agent": pl.String(),
    "sell_unit": pl.String(),
    "is_cross_border": pl.Boolean(),
    "xb_direction": pl.String(),
    "is_es_pt": pl.Boolean(),
    "is_self_trade": pl.Boolean(),
    "side_partially_blank": pl.Boolean(),
    "scope": pl.String(),
    "gate_closure_utc": TS_DTYPE,
    "minutes_to_gct": pl.Float64(),
}

PRICE_SERIES: dict[str, pl.DataType] = {
    "delivery_date": pl.Date(),
    "period": pl.Int16(),
    "period_minutes": pl.Int16(),
    "delivery_start_utc": TS_DTYPE,
    "delivery_end_utc": TS_DTYPE,
    "zone": pl.String(),
    "price_eur_mwh": pl.Float64(),
}


def conform(frame: pl.DataFrame, schema: dict[str, pl.DataType]) -> pl.DataFrame:
    """Select the schema's columns in order and check their dtypes exactly."""
    missing = [c for c in schema if c not in frame.columns]
    if missing:
        raise ValueError(f"missing canonical columns: {missing}")
    out = frame.select(list(schema))
    wrong = {c: str(out.schema[c]) for c, t in schema.items() if out.schema[c] != t}
    if wrong:
        raise TypeError(f"columns with unexpected dtypes: {wrong}")
    return out
