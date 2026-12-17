"""F. Fundamentals: do forecast revisions since day-ahead explain ID3_gct - DA?

REE publishes for every hour of peninsular Spain a D+1 forecast, before 11:00 the day before
(one hour before the day-ahead auction closes), and an H+3 forecast, made three hours before
the hour, of demand, wind and solar PV (e·sios 1775 to 1780, config/sources/esios.yaml). The
revision H+3 - D+1, in GW, is news that arrived after the day-ahead auction. The residual-load
revision is demand minus wind minus solar: more residual load than expected should lift the
intraday price above day-ahead.

Target: ID3_gct - DA (EUR/MWh) per contract of the reference zone, from the start of the
15-minute day-ahead auction. Each quarter-hour takes the revisions of its delivery hour.

Timing: the H+3 forecast of an hour is made three hours before it, while the ID3 window
(the three hours before gate closure, which is 60 to 105 minutes before delivery) is open.
The revisions therefore explain the late price. They do not predict it at the window's
start, and nothing here is a trading signal.

Model: ordinary least squares, walk-forward by month with an expanding window, scored out of
sample against the zero forecast (ID3_gct = DA) and against the training-mean forecast. A
training contract must have closed before the first H+3 forecast of the test month was made,
so the last contracts of the month before, still open then, are left out.
"""

import datetime as dt

import numpy as np
import polars as pl
from numpy.typing import NDArray

from gateclosure.analytics.config import FundamentalsConfig
from gateclosure.analytics.splits import monthly_splits

SERIES = ("demand", "wind", "solar")
REVISIONS = tuple(f"{s}_rev_gw" for s in SERIES)
RESIDUAL = "residual_rev_gw"
HOUR = "hour_utc"
TARGET = "y_eur_mwh"
SPREAD = "id3_gct_minus_da_eur_mwh"
MODELS: dict[str, tuple[str, ...]] = {"residual": (RESIDUAL,), "components": REVISIONS}
# The H+3 forecast of an hour is made three hours before it (REE's definition).
H3_LEAD_MINUTES = 180
FORECAST_MADE = "forecast_made_utc"


def hourly_revisions(esios: pl.DataFrame, config: FundamentalsConfig) -> pl.DataFrame:
    """Per hour (UTC start): H+3 - D+1 of demand, wind and solar in GW, and residual load."""
    pairs = {"demand": config.demand, "wind": config.wind, "solar": config.solar}
    names = [name for pair in pairs.values() for name in pair]
    wide = esios.filter(pl.col("indicator").is_in(names)).pivot(
        on="indicator", index="ts_utc", values="value", aggregate_function="first"
    )
    missing = sorted(set(names) - set(wide.columns))
    if missing:
        raise ValueError(f"e·sios series missing from the store: {', '.join(missing)}")
    # REE publishes hourly energy (MWh in the hour): the mean MW. / 1000 gives GW.
    revisions = [
        ((pl.col(h3) - pl.col(d1)) / 1000.0).alias(f"{series}_rev_gw")
        for series, (d1, h3) in pairs.items()
    ]
    return (
        wide.select(pl.col("ts_utc").alias(HOUR), *revisions)
        .with_columns(
            (pl.col("demand_rev_gw") - pl.col("wind_rev_gw") - pl.col("solar_rev_gw")).alias(
                RESIDUAL
            )
        )
        .drop_nulls()
        .sort(HOUR)
    )


def observations(contracts: pl.DataFrame, revisions: pl.DataFrame, start: dt.date) -> pl.DataFrame:
    """Contracts from `start` with revisions for their hour, and their ID3_gct - DA spread,
    null where the contract did not trade in the ID3 window.

    The spread is known only after the forecast, so contracts without one stay in for the
    walk-forward's monthly cutoff. Use `scored` for statistics of the spread itself.
    """
    hour = pl.col("delivery_start_utc").dt.truncate("1h").cast(revisions.schema[HOUR])
    return (
        contracts.filter(pl.col("delivery_date") >= start)
        .with_columns(hour.alias(HOUR))
        .join(revisions, on=HOUR)
        .select(
            "delivery_date",
            "delivery_start_utc",
            "gate_closure_utc",
            (pl.col(HOUR) - pl.duration(minutes=H3_LEAD_MINUTES)).alias(FORECAST_MADE),
            "month",
            "hour_local",
            pl.col(SPREAD).alias(TARGET),
            *REVISIONS,
            RESIDUAL,
        )
        .sort("delivery_start_utc")
    )


def scored(obs: pl.DataFrame) -> pl.DataFrame:
    """The observations with an ID3_gct - DA spread."""
    return obs.filter(pl.col(TARGET).is_not_null())


def _design(frame: pl.DataFrame, features: tuple[str, ...]) -> NDArray[np.float64]:
    columns = [np.ones(frame.height)]
    columns += [frame.get_column(f).to_numpy().astype(np.float64) for f in features]
    return np.column_stack(columns)


def walk_forward(
    obs: pl.DataFrame, features: tuple[str, ...], min_train_months: int
) -> pl.DataFrame:
    """Out-of-sample y_hat_eur_mwh for each month after the first `min_train_months`.

    Each test month is predicted by OLS on an intercept and `features`, fitted on all earlier
    months only. With no features the forecast is the training mean.
    """
    tested = []
    splits = monthly_splits(
        obs, min_train_months, decided=FORECAST_MADE, known="gate_closure_utc", scored=TARGET
    )
    for _, train, test in splits:
        y = train.get_column(TARGET).to_numpy()
        beta, *_ = np.linalg.lstsq(_design(train, features), y, rcond=None)
        tested.append(test.with_columns(pl.Series("y_hat_eur_mwh", _design(test, features) @ beta)))
    if not tested:
        return obs.clear().with_columns(pl.lit(None, dtype=pl.Float64).alias("y_hat_eur_mwh"))
    return pl.concat(tested)


def binned(obs: pl.DataFrame, edges: tuple[float, ...]) -> pl.DataFrame:
    """Each observation's bin of residual-load revision: 0 below edges[0], len(edges) above
    edges[-1], i between edges[i - 1] and edges[i]."""
    values = obs.get_column(RESIDUAL).to_numpy()
    return obs.with_columns(
        pl.Series("bin", np.searchsorted(np.asarray(edges), values, side="right"), pl.Int64)
    )
