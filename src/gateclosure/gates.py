"""Gate-closure times as polars expressions, from a MarketSpec's versioned rules.

Market-agnostic: the rule kind, offset and scopes all come from config/markets/*.yaml. A
contract closes `offset_minutes` before the start of its delivery (per_product), or before the
start of its delivery hour (hour_round). A block contract starts with its first leg, so the
same expression closes it with that leg.
"""

from zoneinfo import ZoneInfo

import polars as pl

from gateclosure.spec import GateClosureKind, GateClosureRule, MarketSpec
from gateclosure.timeutil import midnight_utc_expr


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
