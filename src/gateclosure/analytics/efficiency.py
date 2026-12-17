"""C. Efficiency: can the late price be predicted from what is known at decision time?

For each tau, a contract's decision time is t = GC - tau. Features see only trades with
trade_ts_utc < t (`trades_before`, enforced again inside `decision_features`):

* vwap_tau: VWAP over [t - w, t), w = vwap_window_minutes. A contract without trades in that
  window has no price at t and drops out
* drift: vwap_tau minus the VWAP over [t - w - d, t - w), d = drift_window_minutes
  (0 when that window is empty, with has_prior = 0)
* da_gap: day-ahead price minus vwap_tau
* log_energy_so_far: log(1 + MWh traded in the contract before t)
* hour of delivery (local), one-hot
* halt_ahead: a scheduled auction halt for the contract's delivery day starts before gate
  closure and ends after t (the auction calendar is known in advance).

Target: ID1_gct - vwap_tau. When tau is shorter than the ID1 window, part of that window lies
before t and is already known. The target then uses only the part at or after t (VWAP over
[max(t, GC - 1h), GC]), so a zero forecast is the martingale benchmark at every tau.

Model: ordinary least squares, walk-forward by month with an expanding window. A training
contract must have closed (its target is known at gate closure) before the test month's
first decision, so the last contracts of the month before, still open then, are left out.
Out-of-sample R^2 = 1 - SSE(model) / SSE(zero forecast). The hit rate is the share of
correct signs.
"""

import numpy as np
import polars as pl
from numpy.typing import NDArray

from gateclosure.analytics.config import EfficiencyConfig
from gateclosure.analytics.prepare import ENERGY, GCT, TS, vwap_where
from gateclosure.analytics.splits import monthly_splits

DECISION = pl.col("decision_utc")
NUMERIC_FEATURES = (
    "drift_eur_mwh",
    "has_prior",
    "da_gap_eur_mwh",
    "log_energy_so_far",
    "halt_ahead",
)
HOURS = 24


def decision_times(calendar: pl.DataFrame, tau_minutes: int) -> pl.DataFrame:
    """Calendar contracts with decision_utc = GC - tau."""
    return calendar.select(
        "delivery_date",
        "delivery_start_utc",
        "gate_closure_utc",
        "hour_local",
        "month",
        "da_price_eur_mwh",
        (GCT - pl.duration(minutes=tau_minutes)).alias("decision_utc"),
    )


def trades_before(zone_trades: pl.DataFrame, decisions: pl.DataFrame) -> pl.DataFrame:
    """Trades strictly before their contract's decision time."""
    return zone_trades.join(
        decisions.select("delivery_start_utc", "decision_utc"), on="delivery_start_utc"
    ).filter(TS < DECISION)


def decision_features(
    past: pl.DataFrame, decisions: pl.DataFrame, halts: pl.DataFrame, config: EfficiencyConfig
) -> pl.DataFrame:
    """Features at each contract's decision time, from `past` trades only.

    `past` must carry decision_utc (see `trades_before`). Trades at or after it are ignored.
    """
    w = pl.duration(minutes=config.vwap_window_minutes)
    wd = pl.duration(minutes=config.vwap_window_minutes + config.drift_window_minutes)
    seen = past.filter(TS < DECISION)
    state = seen.group_by("delivery_start_utc").agg(
        vwap_where(DECISION - w <= TS).alias("vwap_tau_eur_mwh"),
        vwap_where((DECISION - wd <= TS) & (DECISION - w > TS)).alias("vwap_prior_eur_mwh"),
        ENERGY.sum().alias("energy_so_far_mwh"),
    )
    halted = (
        decisions.join(halts, on="delivery_date")
        .filter((pl.col("halt_start_utc") < GCT) & (pl.col("halt_end_utc") > DECISION))
        .select("delivery_start_utc")
        .unique()
        .with_columns(pl.lit(1.0).alias("halt_ahead"))
    )
    vwap_tau = pl.col("vwap_tau_eur_mwh")
    return (
        decisions.join(state, on="delivery_start_utc")
        .filter(vwap_tau.is_not_null() & pl.col("da_price_eur_mwh").is_not_null())
        .join(halted, on="delivery_start_utc", how="left")
        .with_columns(
            (vwap_tau - pl.col("vwap_prior_eur_mwh")).fill_null(0.0).alias("drift_eur_mwh"),
            pl.col("vwap_prior_eur_mwh").is_not_null().cast(pl.Float64).alias("has_prior"),
            (pl.col("da_price_eur_mwh") - vwap_tau).alias("da_gap_eur_mwh"),
            pl.col("energy_so_far_mwh").log1p().alias("log_energy_so_far"),
            pl.col("halt_ahead").fill_null(0.0),
        )
        .sort("delivery_start_utc")
    )


def targets(zone_trades: pl.DataFrame, decisions: pl.DataFrame, id1_minutes: int) -> pl.DataFrame:
    """Per contract: VWAP over [max(t, GC - id1), GC] (target_vwap_eur_mwh)."""
    window_start = pl.max_horizontal(DECISION, GCT - pl.duration(minutes=id1_minutes))
    return (
        zone_trades.join(
            decisions.select("delivery_start_utc", "decision_utc"), on="delivery_start_utc"
        )
        .filter((window_start <= TS) & (TS <= GCT))
        .group_by("delivery_start_utc")
        .agg(vwap_where(TS.is_not_null()).alias("target_vwap_eur_mwh"))
    )


def observations(features: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame:
    """Contracts with features, with y_eur_mwh = target - vwap_tau, null where the contract
    did not trade in the target window.

    Features are known at the decision, the target only later, so unscored contracts stay
    in: the walk-forward takes each month's first decision over all of them.
    """
    return features.join(target, on="delivery_start_utc", how="left").with_columns(
        (pl.col("target_vwap_eur_mwh") - pl.col("vwap_tau_eur_mwh")).alias("y_eur_mwh")
    )


def design_matrix(obs: pl.DataFrame) -> NDArray[np.float64]:
    """Intercept, numeric features and hour-of-delivery dummies (hour 0 is the base)."""
    numeric = obs.select(NUMERIC_FEATURES).to_numpy().astype(np.float64)
    hours = obs.get_column("hour_local").to_numpy().astype(np.int64)
    dummies = (hours[:, None] == np.arange(1, HOURS)[None, :]).astype(np.float64)
    return np.column_stack([np.ones(obs.height), numeric, dummies])


def walk_forward(
    obs: pl.DataFrame, min_train_months: int, *, intercept_only: bool = False
) -> pl.DataFrame:
    """Out-of-sample predictions (y_hat_eur_mwh) for every month after the first ones.

    Each test month is predicted by OLS fitted on all earlier months only. With
    `intercept_only`, the forecast is the training mean of y (a constant-drift benchmark).
    """

    def design(frame: pl.DataFrame) -> NDArray[np.float64]:
        if intercept_only:
            return np.ones((frame.height, 1))
        return design_matrix(frame)

    tested = []
    splits = monthly_splits(
        obs, min_train_months, decided="decision_utc", known="gate_closure_utc", scored="y_eur_mwh"
    )
    for _, train, test in splits:
        y = train.get_column("y_eur_mwh").to_numpy()
        beta, *_ = np.linalg.lstsq(design(train), y, rcond=None)
        tested.append(test.with_columns(pl.Series("y_hat_eur_mwh", design(test) @ beta)))
    if not tested:
        return obs.clear().with_columns(pl.lit(None, dtype=pl.Float64).alias("y_hat_eur_mwh"))
    return pl.concat(tested)


def daily_scores(predicted: pl.DataFrame) -> pl.DataFrame:
    """Per delivery day: n, squared and absolute errors of model and zero forecast, hits."""
    y = pl.col("y_eur_mwh")
    y_hat = pl.col("y_hat_eur_mwh")
    signed = (y != 0) & (y_hat != 0)
    return (
        predicted.group_by("delivery_date")
        .agg(
            pl.len().alias("n"),
            ((y - y_hat) ** 2).sum().alias("sse_model"),
            (y**2).sum().alias("sse_zero"),
            (y - y_hat).abs().sum().alias("sae_model"),
            y.abs().sum().alias("sae_zero"),
            (signed & (y.sign() == y_hat.sign())).sum().cast(pl.Float64).alias("hits"),
            signed.sum().cast(pl.Float64).alias("signed"),
        )
        .sort("delivery_date")
    )
