"""Configuration of the Phase 4 participant-flow analysis (config/flow.yaml)."""

import datetime as dt
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gateclosure.config import DEFAULT_CONFIG_DIR, load_yaml_model

UNREGISTERED = "unregistered"
FOREIGN = "foreign"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Archetype(_Frozen):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    label: str = Field(min_length=1)
    technologies: tuple[str, ...] = ()


class DisclosureConfig(_Frozen):
    min_agents: int = Field(ge=2)
    max_top_agent_share: float = Field(gt=0, le=1)
    fallback: str


class MarkoutConfig(_Frozen):
    horizons_minutes: tuple[int, ...] = Field(min_length=1)
    headline_horizon_minutes: int
    half_window_minutes: float = Field(gt=0)
    bucket_edges_minutes: tuple[int, ...] = Field(min_length=2)

    @model_validator(mode="after")
    def _consistent(self) -> "MarkoutConfig":
        if self.headline_horizon_minutes not in self.horizons_minutes:
            raise ValueError("headline_horizon_minutes must be one of horizons_minutes")
        if self.half_window_minutes >= min(self.horizons_minutes):
            # The reference window must start after the trade, or a markout looks back.
            raise ValueError("half_window_minutes must be shorter than every horizon")
        edges = self.bucket_edges_minutes
        if edges[0] != 0 or list(edges) != sorted(set(edges)):
            raise ValueError("bucket_edges_minutes must start at 0 and increase")
        if self.headline_horizon_minutes not in edges:
            # Trades too late for a headline markout must make up whole buckets, so that
            # disclosure control on the buckets covers them.
            raise ValueError("headline_horizon_minutes must be a bucket edge")
        return self


class LiquidityConfig(_Frozen):
    last_hour_minutes: int = Field(gt=0)
    solar_hours: tuple[int, int]
    path_bin_minutes: int = Field(gt=0)
    path_start_hours: int
    path_end_hours: int

    @model_validator(mode="after")
    def _consistent(self) -> "LiquidityConfig":
        first, last = self.solar_hours
        if not 0 <= first <= last <= 23:
            raise ValueError("solar_hours must be two local hours, first <= last")
        if self.path_start_hours >= self.path_end_hours:
            raise ValueError("path_start_hours must precede path_end_hours")
        if (60 * (self.path_end_hours - self.path_start_hours)) % self.path_bin_minutes:
            raise ValueError("the path window must be a whole number of bins")
        return self

    @property
    def path_bins(self) -> int:
        return 60 * (self.path_end_hours - self.path_start_hours) // self.path_bin_minutes


class ChartConfig(_Frozen):
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    scale: float = Field(gt=0)


class FlowConfig(_Frozen):
    reference_zone: str
    exclude_days: tuple[dt.date, ...] = ()
    exclude_self_trades: bool
    register_dataset: str
    archetypes: tuple[Archetype, ...] = Field(min_length=1)
    unregistered_label: str
    foreign_label: str
    solar_archetype: str
    disclosure: DisclosureConfig
    markouts: MarkoutConfig
    liquidity: LiquidityConfig
    charts: ChartConfig

    @model_validator(mode="after")
    def _consistent(self) -> "FlowConfig":
        ids = [a.id for a in self.archetypes]
        if len(set(ids)) != len(ids) or {UNREGISTERED, FOREIGN} & set(ids):
            raise ValueError(f"archetype ids must be unique and not {UNREGISTERED}/{FOREIGN}")
        techs = [t for a in self.archetypes for t in a.technologies]
        if len(set(techs)) != len(techs):
            raise ValueError("a technology is mapped to more than one archetype")
        for name, value in (
            ("disclosure.fallback", self.disclosure.fallback),
            ("solar_archetype", self.solar_archetype),
        ):
            if value not in ids:
                raise ValueError(f"{name} {value!r} is not an archetype id")
        if self.liquidity.last_hour_minutes not in self.markouts.bucket_edges_minutes:
            raise ValueError("liquidity.last_hour_minutes must be a markout bucket edge")
        return self

    def technology_map(self) -> dict[str, str]:
        return {t: a.id for a in self.archetypes for t in a.technologies}

    def labels(self) -> dict[str, str]:
        out = {a.id: a.label for a in self.archetypes}
        return {**out, UNREGISTERED: self.unregistered_label, FOREIGN: self.foreign_label}

    def order(self) -> list[str]:
        """Archetypes in display order: the configured ones, then unregistered, foreign."""
        return [*(a.id for a in self.archetypes), UNREGISTERED, FOREIGN]


def load_flow_config(config_dir: Path = DEFAULT_CONFIG_DIR) -> FlowConfig:
    return load_yaml_model(config_dir / "flow.yaml", FlowConfig)
