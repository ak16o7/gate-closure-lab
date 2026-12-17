"""Disclosure control: no published archetype or cell may stand for one firm.

A group of legs (an archetype, or a cell such as archetype x delivery hour) is publishable
when at least `min_agents` agents trade in it and the largest agent holds at most
`max_top_agent_share` of its volume over the window. The foreign group has no agent
identity and is exempt. Only pass/fail and counts leave this module.

Blanking a failing cell is not enough when published totals pin it down: every hour's net
positions sum to zero across archetypes, for example, so one blank cell in an hour equals
minus the sum of the others. `complementary_cells` blanks further cells until no blank cell
is determined by the totals (complementary suppression).
"""

from collections.abc import Hashable, Iterable, Mapping, Sequence

import numpy as np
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
                f"{rule.max_top_agent_share:.0%}). Widen it in config/flow.yaml"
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
    """`table` with `values` nulled where the key fails the rule. And how many cells were."""
    ok = allowed.with_columns(pl.lit(value=True).alias("_ok"))
    joined = table.join(ok, on=list(keys), how="left").with_columns(
        (pl.col("_ok").fill_null(value=False) | (pl.col("archetype") == FOREIGN)).alias("_ok")
    )
    suppressed = joined.filter(~pl.col("_ok")).height
    out = joined.with_columns(
        pl.when(pl.col("_ok")).then(pl.col(v)).otherwise(None).alias(v) for v in values
    ).drop("_ok")
    return out, suppressed


def _determined[K: Hashable](
    hidden: set[K], constraints: Sequence[Sequence[K]], order: list[K]
) -> list[K]:
    """Blank cells whose value follows from the published totals: e_i lies in the row space
    of the constraints restricted to the blank cells."""
    cells = [c for c in order if c in hidden]
    rows = [[1.0 if c in con else 0.0 for c in cells] for con in constraints]
    rows = [r for r in rows if any(r)]
    if not rows:
        return []
    a = np.array(rows)
    rank = np.linalg.matrix_rank(a)
    unit = np.eye(len(cells))
    return [
        c for i, c in enumerate(cells) if np.linalg.matrix_rank(np.vstack([a, unit[i]])) == rank
    ]


def _near[K: Hashable](
    hidden: set[K], pinned: Sequence[K], constraints: Sequence[Sequence[K]], order: list[K]
) -> list[K]:
    """Published cells that share a total with a recoverable blank cell."""
    touching = [con for con in constraints if any(c in con for c in pinned)]
    return sorted({k for con in touching for k in con if k not in hidden}, key=order.index)


def complementary_cells[K: Hashable](
    values: Mapping[K, float | None],
    blank: Iterable[K],
    constraints: Sequence[Sequence[K]],
    max_extra: int = 3,
) -> set[K]:
    """`blank` plus the cells that must also be blanked so that no blank cell can be
    recovered from `constraints`, each a set of cells whose total is published.

    It searches, breadth first, for the fewest extra cells (at most `max_extra` at a time)
    that leave no blank cell recoverable, and takes the set with the smallest total |value|.
    One blank cell in a table with row and column totals needs three more, a rectangle,
    which no single step shows. If no such set exists, it blanks the cell that leaves the
    fewest cells recoverable and searches again.
    """
    order = list(values)
    size = {k: abs(values.get(k) or 0.0) for k in order}
    hidden = set(blank)
    while pinned := _determined(hidden, constraints, order):
        level: dict[frozenset[K], list[K]] = {frozenset(): pinned}
        found: list[frozenset[K]] = []
        for _ in range(max_extra):
            nxt: dict[frozenset[K], list[K]] = {}
            for added, still in level.items():
                for k in _near(hidden | added, still, constraints, order):
                    grown = added | {k}
                    if grown not in nxt:
                        nxt[grown] = _determined(hidden | grown, constraints, order)
            found = [added for added, still in nxt.items() if not still]
            if found or not nxt:
                break
            level = nxt
        if found:
            hidden |= min(
                found, key=lambda a: (sum(size[k] for k in a), sorted(map(order.index, a)))
            )
            return hidden
        near = _near(hidden, pinned, constraints, order)
        if not near:
            raise DisclosureError("no cell is left to blank: the table cannot be published")
        hidden.add(
            min(
                near,
                key=lambda k: (len(_determined(hidden | {k}, constraints, order)), size[k]),
            )
        )
    return hidden


def blank_cells(
    table: pl.DataFrame, keys: Sequence[str], values: Sequence[str], cells: set[tuple[object, ...]]
) -> pl.DataFrame:
    """`table` with `values` nulled in the rows whose `keys` are in `cells`."""
    mask = pl.Series([tuple(r) in cells for r in table.select(keys).iter_rows()])
    return table.with_columns(
        pl.when(mask).then(None).otherwise(pl.col(v)).alias(v) for v in values
    )
