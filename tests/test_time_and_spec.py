"""Period-to-UTC mapping and MarketSpec loading."""

import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from gateclosure.spec import Scope, load_market_spec, load_venue_specs
from gateclosure.timeutil import local_midnight_utc, period_start_utc, periods_in_day

CONFIG = Path(__file__).resolve().parents[1] / "config"
MADRID = ZoneInfo("Europe/Madrid")
UTC = dt.UTC


@pytest.mark.parametrize(
    ("day", "quarters", "hours"),
    [
        (dt.date(2025, 3, 30), 92, 23),
        (dt.date(2025, 10, 26), 100, 25),
        (dt.date(2026, 9, 2), 96, 24),
    ],
)
def test_periods_per_day(day: dt.date, quarters: int, hours: int) -> None:
    assert periods_in_day(day, MADRID, 15) == quarters
    assert periods_in_day(day, MADRID, 60) == hours


def test_period_mapping_uses_absolute_time_across_the_autumn_fold() -> None:
    day = dt.date(2025, 10, 26)
    assert period_start_utc(day, 1, MADRID) == dt.datetime(2025, 10, 25, 22, tzinfo=UTC)
    assert period_start_utc(day, 9, MADRID) == dt.datetime(2025, 10, 26, 0, tzinfo=UTC)  # 02:00A
    assert period_start_utc(day, 13, MADRID) == dt.datetime(2025, 10, 26, 1, tzinfo=UTC)  # 02:00B
    assert period_start_utc(day, 100, MADRID) == dt.datetime(2025, 10, 26, 22, 45, tzinfo=UTC)
    with pytest.raises(ValueError, match="does not exist"):
        period_start_utc(day, 101, MADRID)


@given(st.dates(min_value=dt.date(2018, 1, 1), max_value=dt.date(2035, 12, 31)))
def test_periods_tile_the_local_day(day: dt.date) -> None:
    n = periods_in_day(day, MADRID, 15)
    assert n in {92, 96, 100}
    last_end = period_start_utc(day, n, MADRID) + dt.timedelta(minutes=15)
    assert last_end == local_midnight_utc(day + dt.timedelta(days=1), MADRID)


def test_venue_specs_load_es_and_pt_in_spanish_market_time() -> None:
    specs = load_venue_specs("OMIE", CONFIG)
    assert set(specs) == {"ES", "PT"}
    assert {s.timezone for s in specs.values()} == {"Europe/Madrid"}
    es = specs["ES"]
    assert es.gate_closure_rule(dt.date(2026, 9, 2), Scope.INTRAZONAL).offset_minutes == 60
    assert es.product_minutes(dt.date(2025, 3, 18)) == (60,)
    assert es.product_minutes(dt.date(2025, 3, 19)) == (15,)
    assert es.resolution_minutes("day_ahead", dt.date(2025, 9, 30)) == 60
    assert es.resolution_minutes("day_ahead", dt.date(2025, 10, 1)) == 15
    assert [h.name for h in es.halts_on(dt.date(2026, 9, 2))] == ["IDA2", "IDA3"]


def test_overlapping_gate_closure_rules_are_rejected() -> None:
    es = load_market_spec("ES", CONFIG)
    rule = es.gate_closure[0]
    with pytest.raises(ValidationError, match="overlap"):
        es.model_validate(
            {**es.model_dump(), "gate_closure": [rule.model_dump(), rule.model_dump()]}
        )
