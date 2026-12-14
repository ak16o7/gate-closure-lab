"""Phase 2 analytics settings (config/analytics.yaml)."""

import datetime as dt
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gateclosure.config import DEFAULT_CONFIG_DIR, load_yaml_model


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TermStructureConfig(_Frozen):
    bucket_minutes: int = Field(gt=0)
    horizon_minutes: int = Field(gt=0)
    late_window_minutes: tuple[int, int]
    early_window_minutes: tuple[int, int]


class IndicesConfig(_Frozen):
    id3_minutes: int = Field(gt=0)
    id1_minutes: int = Field(gt=0)
    spread_threshold_eur_mwh: float = Field(gt=0)


class EfficiencyConfig(_Frozen):
    taus_minutes: tuple[int, ...] = Field(min_length=1)
    vwap_window_minutes: int = Field(gt=0)
    drift_window_minutes: int = Field(gt=0)
    min_train_months: int = Field(ge=1)


class FundamentalsConfig(_Frozen):
    """e·sios forecast pairs (D+1, H+3) as named in config/sources/esios.yaml."""

    demand: tuple[str, str]
    wind: tuple[str, str]
    solar: tuple[str, str]
    min_train_months: int = Field(ge=1)
    # Bins of residual-load revision (GW) for the chart table.
    bin_edges_gw: tuple[float, ...] = Field(min_length=1)


class OutsideOptionConfig(_Frozen):
    """Imbalance settlement against closing the position late (analytics section H)."""

    # Late price a position could have been closed at: an index of `indices` (id1_gct, id3_gct).
    reference_index: Literal["id1_gct", "id3_gct"]
    # Short and long prices within this distance count as one single price.
    single_price_tolerance_eur_mwh: float = Field(ge=0)


class AuctionsConfig(_Frozen):
    halts: tuple[str, ...] = Field(min_length=1)
    liquidity_window_minutes: int = Field(gt=0)
    jump_window_minutes: int = Field(gt=0)
    placebo_offset_minutes: int = Field(gt=0)
    convergence_bins: int = Field(ge=2)


class CouplingConfig(_Frozen):
    isolated_below: float = Field(gt=0, lt=1)
    coupled_from: float = Field(gt=0, lt=1)
    histogram_bins: int = Field(ge=2)
    hour_blocks: dict[str, tuple[int, int]] = Field(min_length=1)

    @model_validator(mode="after")
    def _ordered(self) -> "CouplingConfig":
        if self.coupled_from <= self.isolated_below:
            raise ValueError("coupled_from must exceed isolated_below")
        return self


class ConcentrationConfig(_Frozen):
    bucket_edges_minutes: tuple[int, ...] = Field(min_length=2)


class ChartsConfig(_Frozen):
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    scale: float = Field(gt=0)


class AnalyticsConfig(_Frozen):
    reference_zone: str
    exclude_days: tuple[dt.date, ...] = ()
    da_quarter_hour_start: dt.date
    term_structure: TermStructureConfig
    indices: IndicesConfig
    efficiency: EfficiencyConfig
    # Optional: needs the e·sios series in the store (`gateclosure esios`, ESIOS_TOKEN).
    fundamentals: FundamentalsConfig | None = None
    outside_option: OutsideOptionConfig | None = None
    auctions: AuctionsConfig
    coupling: CouplingConfig
    concentration: ConcentrationConfig
    charts: ChartsConfig


def load_analytics_config(config_dir: Path = DEFAULT_CONFIG_DIR) -> AnalyticsConfig:
    return load_yaml_model(config_dir / "analytics.yaml", AnalyticsConfig)
