"""Phase 3 settings: the asset (config/assets/*.yaml) and the backtest (config/backtest/*.yaml)."""

import datetime as dt
import math
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gateclosure.config import DEFAULT_CONFIG_DIR, load_yaml_model


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AssetConfig(_Frozen):
    """A battery: power, energy, efficiency, state-of-charge window, cycles and costs."""

    name: str
    power_mw: float = Field(gt=0)
    energy_mwh: float = Field(gt=0)
    round_trip_efficiency: float = Field(gt=0, le=1)
    soc_min_share: float = Field(ge=0, lt=1)
    soc_max_share: float = Field(gt=0, le=1)
    initial_soc_share: float = Field(ge=0, le=1)
    terminal_soc_share: float = Field(ge=0, le=1)
    max_cycles_per_day: float = Field(gt=0)
    degradation_eur_per_mwh_discharged: float = Field(ge=0)
    fee_eur_mwh_per_side: float = Field(ge=0)
    fee_is_placeholder: bool = False
    min_order_mw: float = Field(gt=0)

    @model_validator(mode="after")
    def _soc_window(self) -> "AssetConfig":
        lo, hi = self.soc_min_share, self.soc_max_share
        if not lo < hi:
            raise ValueError("soc_min_share must be below soc_max_share")
        for share in (self.initial_soc_share, self.terminal_soc_share):
            if not lo <= share <= hi:
                raise ValueError("initial and terminal SoC must lie inside the SoC window")
        return self

    @property
    def one_way_efficiency(self) -> float:
        return math.sqrt(self.round_trip_efficiency)

    @property
    def duration_hours(self) -> float:
        return self.energy_mwh / self.power_mw


class ReplayConfig(_Frozen):
    step_minutes: int = Field(gt=0, le=60)

    @model_validator(mode="after")
    def _divides_the_hour(self) -> "ReplayConfig":
        if 60 % self.step_minutes:
            raise ValueError("step_minutes must divide 60")
        return self


class MarkConfig(_Frozen):
    vwap_window_minutes: int = Field(gt=0)
    max_mark_age_minutes: int = Field(gt=0)


class CostConfig(_Frozen):
    roll_window_minutes: int = Field(gt=0)
    roll_min_pairs: int = Field(ge=2)
    fallback_pair_seconds: int = Field(gt=0)
    fallback_statistic: Literal["median_abs_change", "median_nonzero_abs_change"] = (
        "median_nonzero_abs_change"
    )
    fallback_lookback_days: int = Field(ge=1)
    fallback_bucket_edges_minutes: tuple[int, ...] = Field(min_length=2)
    sigma_min_changes: int = Field(ge=2)


class FillConfig(_Frozen):
    participation_cap: float = Field(gt=0, le=1)
    impact_kappa: float = Field(ge=0)
    hybrid_switch_minutes: int = Field(ge=0)


class StrategyConfig(_Frozen):
    hysteresis_eur: float = Field(ge=0)
    imbalance_penalty_eur_mwh: float = Field(gt=0)


class SettlementConfig(_Frozen):
    imbalance_premium_eur_mwh: float = Field(ge=0)


class SensitivityConfig(_Frozen):
    participation_cap: tuple[float, ...] = ()
    step_minutes: tuple[int, ...] = ()
    duration_hours: tuple[float, ...] = ()
    fee_eur_mwh_per_side: tuple[float, ...] = ()
    degradation_eur_per_mwh_discharged: tuple[float, ...] = ()


class ChartConfig(_Frozen):
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    scale: float = Field(gt=0)


class BacktestReportConfig(_Frozen):
    fill_bucket_edges_minutes: tuple[int, ...] = Field(min_length=2)
    charts: ChartConfig


class BacktestConfig(_Frozen):
    reference_zone: str
    asset: str
    exclude_days: tuple[dt.date, ...] = ()
    replay: ReplayConfig
    mark: MarkConfig
    costs: CostConfig
    fills: FillConfig
    strategy: StrategyConfig
    settlement: SettlementConfig
    sensitivities: SensitivityConfig = SensitivityConfig()
    report: BacktestReportConfig


BACKTEST_CONFIG_NAME = "default"


def load_backtest_config(
    config_dir: Path = DEFAULT_CONFIG_DIR, name: str = BACKTEST_CONFIG_NAME
) -> BacktestConfig:
    return load_yaml_model(config_dir / "backtest" / f"{name}.yaml", BacktestConfig)


def load_asset_config(
    config_dir: Path = DEFAULT_CONFIG_DIR, name: str = "bess_default"
) -> AssetConfig:
    return load_yaml_model(config_dir / "assets" / f"{name}.yaml", AssetConfig)
