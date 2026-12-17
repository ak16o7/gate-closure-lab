"""Phase 3 settings: the asset (config/assets/*.yaml) and the backtest (config/backtest/*.yaml)."""

import datetime as dt
import math
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gateclosure.config import DEFAULT_CONFIG_DIR, load_yaml_model


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class OperatorFee(_Frozen):
    """OMIE's fixed monthly payment per MW of available power, from a date on."""

    effective_from: dt.date
    eur_per_mw_month: float = Field(ge=0)
    source: str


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
    operator_fee_availability_share: float = Field(default=0.0, ge=0, le=1)
    operator_fees: tuple[OperatorFee, ...] = ()
    min_order_mw: float = Field(gt=0)

    @model_validator(mode="after")
    def _soc_window(self) -> "AssetConfig":
        lo, hi = self.soc_min_share, self.soc_max_share
        if not lo < hi:
            raise ValueError("soc_min_share must be below soc_max_share")
        for share in (self.initial_soc_share, self.terminal_soc_share):
            if not lo <= share <= hi:
                raise ValueError("initial and terminal SoC must lie inside the SoC window")
        dates = [fee.effective_from for fee in self.operator_fees]
        if dates != sorted(set(dates)):
            raise ValueError("operator_fees must have strictly increasing effective_from dates")
        return self

    def operator_fee(self, day: dt.date) -> OperatorFee | None:
        """The fee in force on `day`: the latest one that took effect on or before it."""
        applicable = [fee for fee in self.operator_fees if fee.effective_from <= day]
        if self.operator_fees and not applicable:
            raise LookupError(f"no operator fee configured for {day}")
        return applicable[-1] if applicable else None

    def operator_fee_eur_per_day(self, day: dt.date) -> float:
        """The monthly fee on the available power (power x availability), spread evenly over
        the 365 days of the annualisation, so a year of days adds up to 12 monthly payments."""
        fee = self.operator_fee(day)
        if fee is None:
            return 0.0
        monthly = self.power_mw * self.operator_fee_availability_share * fee.eur_per_mw_month
        return monthly * 12 / 365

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
    # The window ends this many days before the traded day. Contracts for D open on D-1
    # while D-1's own contracts still trade, so 1 would let a decision see later trades.
    fallback_lag_days: int = Field(ge=2)
    fallback_bucket_edges_minutes: tuple[int, ...] = Field(min_length=2)
    sigma_min_changes: int = Field(ge=2)


class FillConfig(_Frozen):
    participation_cap: float = Field(gt=0, le=1)
    impact_kappa: float = Field(ge=0)
    hybrid_switch_minutes: int = Field(ge=0)
    # What a taker fill (M1, and M3 near gate closure) is priced from: "mark", the reference
    # price at the decision, "last", the last trade before it, or "window", the VWAP of the
    # trades in the fill window itself.
    taker_price: Literal["mark", "last", "window"] = "mark"


class StrategyConfig(_Frozen):
    hysteresis_eur: float = Field(ge=0)
    imbalance_penalty_eur_mwh: float = Field(gt=0)
    terminal_soc_penalty_eur_mwh: float = Field(gt=0)


class SettlementConfig(_Frozen):
    # "esios": the reference zone's published imbalance prices where the store has them, the
    # proxy elsewhere. "proxy": the proxy only.
    imbalance_prices: Literal["esios", "proxy"] = "proxy"
    imbalance_premium_eur_mwh: float = Field(ge=0)
    # Grid price for the energy a day ends above (or below) the terminal state of charge.
    end_of_day_energy_price: Literal["day_ahead_mean"] = "day_ahead_mean"


class ExpectedImbalanceConfig(_Frozen):
    """B3_EXP: B3 whose decisions price imbalance at its expected cost instead of a penalty.

    The expected cost per local delivery hour is the mean of (short price - ID1_gct) and
    (ID1_gct - long price) over the quarter-hours of the `lookback_days` delivery days that
    end `lag_days` before the day traded, floored at `min_premium_eur_mwh`.
    """

    # Late price an open position is measured against (an index of config/analytics.yaml).
    reference_index: Literal["id1_gct", "id3_gct"]
    lookback_days: int = Field(ge=1)
    lag_days: int = Field(ge=1)
    min_premium_eur_mwh: float = Field(ge=0)


class SensitivityConfig(_Frozen):
    participation_cap: tuple[float, ...] = ()
    step_minutes: tuple[int, ...] = ()
    duration_hours: tuple[float, ...] = ()
    fee_eur_mwh_per_side: tuple[float, ...] = ()
    degradation_eur_per_mwh_discharged: tuple[float, ...] = ()
    half_spread_scale: tuple[float, ...] = ()
    taker_price: tuple[Literal["mark", "last", "window"], ...] = ()
    expected_imbalance: ExpectedImbalanceConfig | None = None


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
