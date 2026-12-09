"""MarketSpec: everything market-specific, loaded from config/markets/<zone>.yaml.

Gate-closure rules, products and halts are versioned by delivery date, so a regime change
(such as the move from 24 hourly rounds to 96 quarter-hourly rounds) is a config edit with an
effective date, never a code change.
"""

import datetime as dt
import itertools
from enum import StrEnum
from pathlib import Path
from typing import Self
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from gateclosure.config import DEFAULT_CONFIG_DIR, load_yaml_model


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _Versioned(_Frozen):
    """Applies to delivery dates in [effective_from, effective_to] (open-ended if no end)."""

    effective_from: dt.date
    effective_to: dt.date | None = None

    @model_validator(mode="after")
    def _check_dates(self) -> Self:
        if self.effective_to is not None and self.effective_to < self.effective_from:
            raise ValueError("effective_to is before effective_from")
        return self

    def applies_to(self, day: dt.date) -> bool:
        return self.effective_from <= day and (
            self.effective_to is None or day <= self.effective_to
        )


class Scope(StrEnum):
    INTRAZONAL = "intrazonal"
    CROSS_ZONAL = "cross_zonal"
    CONTROL_AREA = "control_area"


class GateClosureKind(StrEnum):
    HOUR_ROUND = "hour_round"
    PER_PRODUCT = "per_product"


class GateClosureRule(_Versioned):
    name: str
    kind: GateClosureKind
    offset_minutes: int = Field(ge=0)
    scopes: tuple[Scope, ...] = Field(min_length=1)


class ProductRule(_Versioned):
    minutes: int = Field(gt=0)


class AuctionHalt(_Versioned):
    name: str
    start_local: dt.time
    end_local: dt.time
    halts_continuous: bool
    # Held on day X for delivery day X + delivery_day_offset.
    delivery_day_offset: int = Field(ge=0)


class ContractOpening(_Frozen):
    day_offset: int = Field(le=0)
    local_time: dt.time


class Imbalance(_Frozen):
    settlement_period_minutes: int = Field(gt=0)
    price_source: str


class Regime(_Frozen):
    start: dt.date
    label: str


class MarketSpec(_Frozen):
    zone: str
    name: str
    venue: str
    timezone: str
    eic: str
    products: tuple[ProductRule, ...] = Field(min_length=1)
    price_resolution: dict[str, tuple[ProductRule, ...]] = Field(default_factory=dict)
    gate_closure: tuple[GateClosureRule, ...] = Field(min_length=1)
    contract_opening: ContractOpening
    auction_halts: tuple[AuctionHalt, ...] = ()
    imbalance: Imbalance
    regimes: tuple[Regime, ...] = ()

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value

    @model_validator(mode="after")
    def _no_overlapping_rules(self) -> Self:
        for scope in Scope:
            rules = sorted(
                (r for r in self.gate_closure if scope in r.scopes), key=lambda r: r.effective_from
            )
            for before, after in itertools.pairwise(rules):
                if before.effective_to is None or before.effective_to >= after.effective_from:
                    raise ValueError(
                        f"gate-closure rules '{before.name}' and '{after.name}' overlap for {scope}"
                    )
        return self

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def gate_closure_rule(self, day: dt.date, scope: Scope) -> GateClosureRule:
        for rule in self.gate_closure:
            if scope in rule.scopes and rule.applies_to(day):
                return rule
        raise LookupError(f"{self.zone}: no gate-closure rule for {scope} on {day}")

    def product_minutes(self, day: dt.date) -> tuple[int, ...]:
        return tuple(p.minutes for p in self.products if p.applies_to(day))

    def resolution_minutes(self, series: str, day: dt.date) -> int:
        """Period length of a published price series (day_ahead, intraday_auction, ...)."""
        matches = [r.minutes for r in self.price_resolution.get(series, ()) if r.applies_to(day)]
        if len(matches) != 1:
            raise LookupError(f"{self.zone}: {len(matches)} resolutions for {series} on {day}")
        return matches[0]

    def halts_on(self, day: dt.date) -> tuple[AuctionHalt, ...]:
        return tuple(h for h in self.auction_halts if h.applies_to(day) and h.halts_continuous)


def load_market_spec(zone: str, config_dir: Path = DEFAULT_CONFIG_DIR) -> MarketSpec:
    return load_yaml_model(config_dir / "markets" / f"{zone.lower()}.yaml", MarketSpec)


def load_venue_specs(venue: str, config_dir: Path = DEFAULT_CONFIG_DIR) -> dict[str, MarketSpec]:
    """All zones operated by `venue`, keyed by zone code."""
    specs = (
        load_yaml_model(path, MarketSpec)
        for path in sorted((config_dir / "markets").glob("*.yaml"))
    )
    found = {spec.zone: spec for spec in specs if spec.venue == venue}
    if not found:
        raise LookupError(f"no market spec with venue {venue!r} in {config_dir / 'markets'}")
    return found
