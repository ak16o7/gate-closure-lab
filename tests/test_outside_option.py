"""The outside option: per-contract cost of staying open against closing late."""

import datetime as dt

import polars as pl
import pytest

from gateclosure.analytics import outside_option as oo
from gateclosure.imbalance import LONG_PRICE, SHORT_PRICE

UTC = dt.UTC
START = dt.date(2025, 10, 1)


def _contracts() -> pl.DataFrame:
    t0 = dt.datetime(2025, 10, 1, 10, 0, tzinfo=UTC)
    quarter, hour = dt.timedelta(minutes=15), dt.timedelta(hours=1)
    starts = [t0 + i * quarter for i in range(4)] + [t0 + 5 * hour, t0 - dt.timedelta(days=2)]
    ends = [s + quarter for s in starts[:4]] + [starts[4] + hour, starts[5] + quarter]
    return pl.DataFrame(
        {
            "delivery_date": [dt.date(2025, 10, 1)] * 5 + [dt.date(2025, 9, 29)],
            "delivery_start_utc": starts,
            "delivery_end_utc": ends,
            "hour_local": [12, 12, 12, 12, 17, 12],
            "id1_gct_eur_mwh": [100.0, 100.0, None, 50.0, 80.0, 70.0],
        },
        schema_overrides={
            "delivery_start_utc": pl.Datetime("us", "UTC"),
            "delivery_end_utc": pl.Datetime("us", "UTC"),
        },
    )


def _prices(contracts: pl.DataFrame) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "delivery_start_utc": contracts.get_column("delivery_start_utc"),
            LONG_PRICE: [90.0, 120.0, 60.0, None, 70.0, 60.0],
            SHORT_PRICE: [130.0, 120.0, 90.0, 40.0, 95.0, 90.0],
        }
    )


def _observations() -> pl.DataFrame:
    contracts = _contracts()
    return oo.observations(
        contracts,
        _prices(contracts),
        reference="id1_gct_eur_mwh",
        start=START,
        period_minutes=15,
        single_tolerance_eur_mwh=0.01,
    )


def test_only_priced_quarter_hours_from_the_start_are_kept() -> None:
    obs = _observations()
    # Dropped: the contract without a long price, the hourly one, the one before START.
    assert obs.height == 3
    assert obs.get_column("delivery_date").min() == START


def test_costs_are_positive_when_closing_late_was_better() -> None:
    obs = _observations()
    first = obs.row(0, named=True)
    assert first[oo.SHORT_COST] == pytest.approx(130.0 - 100.0)  # short paid 30 more
    assert first[oo.LONG_COST] == pytest.approx(100.0 - 90.0)  # long received 10 less
    assert first[oo.DUAL] == pytest.approx(first[oo.SHORT_COST] + first[oo.LONG_COST])
    assert first[oo.SINGLE] == 0.0
    second = obs.row(1, named=True)
    assert second[oo.SINGLE] == 1.0
    assert second[oo.LONG_COST] == pytest.approx(-20.0)  # staying long paid 20 more


def test_a_contract_without_a_late_price_counts_as_priced_but_has_no_cost() -> None:
    third = _observations().row(2, named=True)
    assert third[oo.DEFINED] == 0.0
    assert third[oo.SHORT_COST] is None
    assert third[oo.LONG_COST] is None
    assert third[oo.DUAL] == pytest.approx(30.0)
