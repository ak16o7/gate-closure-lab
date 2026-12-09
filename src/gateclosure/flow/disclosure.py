"""Disclosure control: no published archetype or cell may stand for one firm.

A group of legs (an archetype, or a cell such as archetype x delivery hour) is publishable
when at least `min_agents` agents trade in it and the largest agent holds at most
`max_top_agent_share` of its volume over the window. The foreign group has no agent
identity and is exempt. Only pass/fail and counts leave this module.
"""

from collections.abc import Iterable, Sequence

import polars as pl

from gateclosure.flow.config import FOREIGN, DisclosureConfig


class DisclosureError(RuntimeError):
    """The configured fallback archetype itself fails the disclosure rule."""


def dominance(agents: pl.DataFrame, keys: Sequence[str]) -> pl.DataFrame:
    """Per key: number of agents and the largest agent's share of the key's volume."""
    per_agent = agents.group_by(*keys, "agent").agg(pl.col("energy_mwh").sum())
    return per_agent.group_by(*keys).agg(
        pl.len().alias("agents"),
        (pl.col("energy_mwh").max() / pl.col("energy_mwh").sum()).alias("top_agent_share"),
    )


def _passes(rule: DisclosureConfig) -> pl.Expr:
    return (pl.col("agents") >= rule.min_agents) & (
        pl.col("top_agent_share") <= rule.max_top_agent_share
    )


def relabel(frame: pl.DataFrame, mapping: dict[str, str]) -> pl.DataFrame:
    return frame.with_columns(
        pl.col("archetype").replace_strict(mapping, default=pl.col("archetype"))
    )


def merge_archetypes(
    agents: pl.DataFrame, rule: DisclosureConfig, archetypes: Iterable[str]
) -> dict[str, str]:
    """archetype -> published archetype: groups failing the rule join the fallback."""
    mapping = {a: a for a in archetypes}
    while True:
        dom = dominance(relabel(agents, mapping), ["archetype"])
        failing = set(
            dom.filter(~_passes(rule) & (pl.col("archetype") != FOREIGN))
            .get_column("archetype")
            .to_list()
        )
        if not failing:
            return mapping
        if rule.fallback in failing:
            raise DisclosureError(
                f"the fallback archetype {rule.fallback!r} fails the disclosure rule "
                f"(at least {rule.min_agents} agents, top agent at most "
                f"{rule.max_top_agent_share:.0%}); widen it in config/flow.yaml"
            )
        mapping = {
            a: rule.fallback if target in failing else target for a, target in mapping.items()
        }


def allowed_cells(
    agents: pl.DataFrame, keys: Sequence[str], rule: DisclosureConfig
) -> pl.DataFrame:
    """The key combinations that pass the rule (foreign cells always pass)."""
    dom = dominance(agents, keys)
    return dom.filter(_passes(rule)).select(keys)


def keep_allowed(
    table: pl.DataFrame,
    allowed: pl.DataFrame,
    keys: Sequence[str],
    values: Sequence[str],
) -> tuple[pl.DataFrame, int]:
    """`table` with `values` nulled where the key fails the rule; and how many cells were."""
    ok = allowed.with_columns(pl.lit(value=True).alias("_ok"))
    joined = table.join(ok, on=list(keys), how="left").with_columns(
        (pl.col("_ok").fill_null(value=False) | (pl.col("archetype") == FOREIGN)).alias("_ok")
    )
    suppressed = joined.filter(~pl.col("_ok")).height
    out = joined.with_columns(
        pl.when(pl.col("_ok")).then(pl.col(v)).otherwise(None).alias(v) for v in values
    ).drop("_ok")
    return out, suppressed
