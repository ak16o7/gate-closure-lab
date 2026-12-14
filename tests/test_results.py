"""reports/results.json model: validation, purity and exact round-trips."""

import datetime as dt
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from gateclosure.report.results import (
    LAST_PHASE,
    ConfidenceInterval,
    Metric,
    PhaseState,
    Results,
    Window,
    dumps_results,
    load_results,
    save_results,
    with_metric,
    with_phase,
)

WINDOW = Window(start=dt.date(2025, 10, 1), end=dt.date(2026, 9, 10))


def _metric(**overrides: object) -> Metric:
    fields: dict[str, object] = {
        "value": 1.5,
        "unit": "EUR/MWh",
        "n": 10,
        "n_counts": "delivery days",
        "window": WINDOW,
    }
    fields.update(overrides)
    return Metric.model_validate(fields)


def test_window_rejects_end_before_start() -> None:
    with pytest.raises(ValidationError, match="before its start"):
        Window(start=dt.date(2026, 1, 2), end=dt.date(2026, 1, 1))


@pytest.mark.parametrize(
    "overrides",
    [{"n": 0}, {"unit": ""}, {"n_counts": ""}, {"value": float("nan")}, {"value": float("inf")}],
)
def test_metric_requires_n_unit_and_a_finite_value(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _metric(**overrides)


def test_confidence_interval_only_accepts_day_block_bootstrap() -> None:
    with pytest.raises(ValidationError):
        ConfidenceInterval.model_validate(
            {"low": 0.0, "high": 1.0, "method": "iid_bootstrap", "n_resamples": 10, "seed": 1}
        )


def test_confidence_interval_rejects_inverted_bounds() -> None:
    with pytest.raises(ValidationError, match="below its low"):
        ConfidenceInterval(low=2.0, high=1.0, n_resamples=10, seed=1)


def test_unknown_phase_and_bad_metric_keys_are_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown phase keys"):
        with_phase(
            Results(), phase=LAST_PHASE + 1, status=PhaseState.COMPLETE, on=dt.date(2026, 12, 9)
        )
    with pytest.raises(ValidationError, match="dotted snake_case"):
        with_metric(Results(), "Volume Per Day", _metric())


def test_transforms_do_not_mutate_their_input() -> None:
    original = Results()
    updated = with_metric(
        with_phase(original, phase=0, status=PhaseState.COMPLETE, on=dt.date(2026, 12, 9)),
        "market.volume_per_day",
        _metric(),
    )
    assert original == Results()
    assert set(updated.phases) == {"0"}
    assert set(updated.metrics) == {"market.volume_per_day"}


def test_missing_file_loads_as_empty(tmp_path: Path) -> None:
    assert load_results(tmp_path / "absent.json") == Results()


def test_serialisation_is_deterministic_with_lf_endings(tmp_path: Path) -> None:
    results = with_metric(Results(), "b.metric", _metric())
    results = with_metric(results, "a.metric", _metric(value=-3.25))
    path = tmp_path / "reports" / "results.json"
    save_results(results, path)
    first = path.read_bytes()
    save_results(load_results(path), path)
    assert path.read_bytes() == first
    assert b"\r\n" not in first
    assert first.endswith(b"}\n")
    assert first.index(b'"a.metric"') < first.index(b'"b.metric"')


finite = st.floats(allow_nan=False, allow_infinity=False)
dates = st.dates(min_value=dt.date(2018, 6, 1), max_value=dt.date(2030, 12, 31))


@st.composite
def metrics(draw: st.DrawFn) -> Metric:
    start, end = sorted((draw(dates), draw(dates)))
    low, high = sorted((draw(finite), draw(finite)))
    ci = draw(
        st.none()
        | st.just(
            ConfidenceInterval(
                low=low,
                high=high,
                n_resamples=draw(st.integers(1, 10_000)),
                seed=draw(st.integers(0, 2**32)),
            )
        )
    )
    return Metric(
        value=draw(finite),
        unit=draw(st.sampled_from(["EUR/MWh", "MWh", "EUR/MW/yr", "share"])),
        n=draw(st.integers(1, 10**7)),
        n_counts=draw(st.sampled_from(["delivery days", "trades", "quarter-hours"])),
        window=Window(start=start, end=end),
        ci=ci,
    )


@given(
    st.dictionaries(
        st.from_regex(r"[a-z][a-z0-9_]{0,8}(\.[a-z0-9_]{1,8}){0,2}", fullmatch=True),
        metrics(),
        max_size=5,
    )
)
def test_any_valid_results_round_trip_exactly(metric_map: dict[str, Metric]) -> None:
    results = Results(metrics=metric_map)
    assert Results.model_validate_json(dumps_results(results)) == results
