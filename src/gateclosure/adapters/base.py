"""Adapter protocol: venue-specific parsed trades in, canonical trades (SPEC 3.1) out."""

from typing import Protocol

import polars as pl


class TradesAdapter(Protocol):
    venue: str

    def to_canonical(self, parsed: pl.DataFrame) -> pl.DataFrame:
        """Map one parsed trades file onto the canonical trade schema."""
        ...
