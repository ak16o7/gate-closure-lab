"""e·sios inputs: token handling, requests, parsing, settlement prices and forecast revisions.

Everything runs on mocked transports and synthetic files. No test reaches the network.
"""

import datetime as dt
import json
from pathlib import Path

import httpx
import numpy as np
import polars as pl
import pytest
from typer.testing import CliRunner

from gateclosure.analytics import fundamentals
from gateclosure.analytics.config import load_analytics_config
from gateclosure.cli import app
from gateclosure.envfile import load_env_file
from gateclosure.imbalance import LONG_PRICE, SHORT_PRICE, contract_imbalance_prices
from gateclosure.ingest.downloader import Downloader, Outcome, load_manifest
from gateclosure.ingest.esios import (
    EsiosSpec,
    MissingTokenError,
    build_esios,
    download_indicators,
    esios_headers,
    indicator_requests,
    load_esios_spec,
    needs_refresh,
    parse_indicator,
)
from gateclosure.qa.esios import esios_coverage
from gateclosure.spec import load_market_spec
from gateclosure.store import ESIOS, read_table
from gateclosure.strategy.config import load_backtest_config
from gateclosure.strategy.rolling import imbalance_prices
from synthetic_day import synthetic_day

CONFIG = Path(__file__).resolve().parents[1] / "config"
SECRET = "0123456789abcdef" * 4
UTC = dt.UTC


@pytest.fixture
def spec() -> EsiosSpec:
    return load_esios_spec(CONFIG)


# .env ----------------------------------------------------------------------------------------


def test_env_file_sets_only_missing_names_and_returns_no_values(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "﻿# local secrets\n\nESIOS_TOKEN=abc123\nENTSOE_TOKEN='quoted'\nKEEP=file\n"
        "export EMPTY=\nnot a line\n",
        encoding="utf-8",
    )
    environ = {"KEEP": "environment"}
    loaded = load_env_file(path, environ)
    assert loaded == ("ESIOS_TOKEN", "ENTSOE_TOKEN")
    assert environ == {"KEEP": "environment", "ESIOS_TOKEN": "abc123", "ENTSOE_TOKEN": "quoted"}
    assert "abc123" not in repr(loaded)


def test_a_missing_env_file_changes_nothing(tmp_path: Path) -> None:
    environ: dict[str, str] = {}
    assert load_env_file(tmp_path / ".env", environ) == ()
    assert environ == {}


# Requests --------------------------------------------------------------------------------------


def test_headers_need_the_token(spec: EsiosSpec) -> None:
    with pytest.raises(MissingTokenError, match="ESIOS_TOKEN"):
        esios_headers(spec, {})
    headers = esios_headers(spec, {"ESIOS_TOKEN": SECRET})
    assert headers["x-api-key"] == SECRET
    assert "application/vnd.esios-api-v1+json" in headers["Accept"]


def test_one_request_per_utc_month_with_the_geography(spec: EsiosSpec) -> None:
    requests = indicator_requests(
        spec, "imbalance_long", dt.date(2025, 12, 20), dt.date(2026, 2, 3)
    )
    assert [r.filename for r in requests] == [
        "imbalance_long_686_202512.json",
        "imbalance_long_686_202601.json",
        "imbalance_long_686_202602.json",
    ]
    assert requests[1].url == (
        "https://api.esios.ree.es/indicators/686?start_date=2026-01-01T00:00:00Z"
        "&end_date=2026-01-31T23:59:59Z&geo_ids[]=8741"
    )
    assert requests[1].relpath == "esios/imbalance_long/imbalance_long_686_202601.json"


def test_a_month_is_fetched_again_until_it_settles(spec: EsiosSpec) -> None:
    (request,) = indicator_requests(
        spec, "imbalance_long", dt.date(2026, 3, 1), dt.date(2026, 3, 1)
    )
    early = dt.datetime(2026, 5, 1, tzinfo=UTC)
    late = dt.datetime(2026, 8, 1, tzinfo=UTC)
    assert needs_refresh(request, None, 120)
    assert needs_refresh(request, early, 120)
    assert not needs_refresh(request, late, 120)
    assert not needs_refresh(request, early, 0)


def _indicator_payload(indicator_id: int, start: dt.datetime, values: list[float | None]) -> bytes:
    step = dt.timedelta(minutes=15)
    rows = [
        {
            "value": v,
            "datetime": (start + i * step)
            .astimezone(dt.timezone(dt.timedelta(hours=1)))
            .isoformat(),
            "datetime_utc": (start + i * step).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "geo_id": 8741,
            "geo_name": "Península",
        }
        for i, v in enumerate(values)
    ]
    rows.append({**rows[0], "geo_id": 8742, "geo_name": "Baleares"})
    return json.dumps({"indicator": {"id": indicator_id, "values": rows}}).encode()


def test_the_token_goes_in_a_header_never_into_the_manifest(
    spec: EsiosSpec, tmp_path: Path
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        start = dt.datetime(2026, 3, 1, tzinfo=UTC)
        return httpx.Response(200, content=_indicator_payload(686, start, [10.0, 12.0]))

    only = spec.model_copy(
        update={"indicators": {"imbalance_long": spec.indicators["imbalance_long"]}}
    )
    client = httpx.Client(
        transport=httpx.MockTransport(handler), headers=esios_headers(only, {"ESIOS_TOKEN": SECRET})
    )
    with Downloader(only, tmp_path, client=client, sleep=lambda _: None) as downloader:
        summary = download_indicators(downloader, only, dt.date(2026, 3, 1), dt.date(2026, 3, 31))
    assert summary.count(Outcome.DOWNLOADED) == 1
    assert seen[0].headers["x-api-key"] == SECRET
    manifest = (tmp_path / "manifest.jsonl").read_text(encoding="utf-8")
    assert SECRET not in manifest
    assert next(iter(load_manifest(tmp_path).values())).http_status == 200


def test_build_keeps_one_geography_in_utc(spec: EsiosSpec, tmp_path: Path) -> None:
    raw, store = tmp_path / "raw", tmp_path / "store"
    folder = raw / "esios" / "imbalance_long"
    folder.mkdir(parents=True)
    start = dt.datetime(2026, 3, 28, 23, 0, tzinfo=UTC)
    (folder / "imbalance_long_686_202603.json").write_bytes(
        _indicator_payload(686, start, [1.0, None, 3.0])
    )
    only = spec.model_copy(
        update={"indicators": {"imbalance_long": spec.indicators["imbalance_long"]}}
    )
    table = build_esios(raw, store, only)
    assert table.get_column("geo_id").unique().to_list() == [8741]
    assert table.get_column("ts_utc").to_list()[0] == start
    assert table.get_column("value").to_list() == [1.0, None, 3.0]
    assert read_table(store, ESIOS).equals(table)
    parsed = parse_indicator(folder / "imbalance_long_686_202603.json", "imbalance_long")
    assert parsed.height == 4  # both geographies before the filter


def test_esios_without_a_token_skips_and_succeeds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.delenv("ESIOS_TOKEN", raising=False)
    result = CliRunner().invoke(app, ["esios", "--config-dir", str(CONFIG)])
    assert result.exit_code == 0, result.output
    assert "ESIOS_TOKEN not set" in result.output


def test_qa_coverage_counts_missing_values_on_the_grid(spec: EsiosSpec) -> None:
    tz = load_market_spec("ES", CONFIG).tz
    day = dt.date(2026, 3, 29)  # spring DST: 92 quarter-hours, 23 hours
    lo = dt.datetime(2026, 3, 28, 23, 0, tzinfo=UTC)
    ts = [lo + dt.timedelta(minutes=15 * i) for i in range(92)]
    table = pl.DataFrame(
        {
            "indicator": ["imbalance_long"] * 91 + ["wind_d1"] * 23,
            "ts_utc": ts[:91] + [lo + dt.timedelta(hours=h) for h in range(23)],
            "value": [1.0] * 114,
        },
        schema={"indicator": pl.String, "ts_utc": pl.Datetime("us", "UTC"), "value": pl.Float64},
    )
    cov = esios_coverage(table, spec, [day], tz).filter(
        pl.col("indicator").is_in(["imbalance_long", "wind_d1"])
    )
    assert cov.select("indicator", "expected", "present", "missing").rows() == [
        ("imbalance_long", 92, 91, 1),
        ("wind_d1", 23, 23, 0),
    ]


# Settlement --------------------------------------------------------------------------------


def _contracts(minutes: int, n: int) -> pl.DataFrame:
    start = dt.datetime(2026, 3, 30, 0, 0, tzinfo=UTC)
    starts = [start + dt.timedelta(minutes=minutes * i) for i in range(n)]
    return pl.DataFrame(
        {
            "delivery_start_utc": starts,
            "delivery_end_utc": [s + dt.timedelta(minutes=minutes) for s in starts],
        },
        schema={
            "delivery_start_utc": pl.Datetime("us", "UTC"),
            "delivery_end_utc": pl.Datetime("us", "UTC"),
        },
    )


def _isp_prices(n: int, missing: int | None = None) -> pl.DataFrame:
    start = dt.datetime(2026, 3, 30, 0, 0, tzinfo=UTC)
    long_ = [float(i) for i in range(n)]
    short = [float(i) + 30.0 for i in range(n)]
    if missing is not None:
        long_[missing] = None  # type: ignore[call-overload]
    return pl.DataFrame(
        {
            "ts_utc": [start + dt.timedelta(minutes=15 * i) for i in range(n)],
            LONG_PRICE: long_,
            SHORT_PRICE: short,
        },
        schema={
            "ts_utc": pl.Datetime("us", "UTC"),
            LONG_PRICE: pl.Float64,
            SHORT_PRICE: pl.Float64,
        },
    )


def test_quarter_hour_contracts_take_their_own_settlement_period() -> None:
    per = contract_imbalance_prices(_contracts(15, 4), _isp_prices(6), 15)
    assert per.get_column(LONG_PRICE).to_list() == [0.0, 1.0, 2.0, 3.0]
    assert per.get_column(SHORT_PRICE).to_list() == [30.0, 31.0, 32.0, 33.0]


def test_an_hourly_contract_averages_its_four_periods_and_needs_all_of_them() -> None:
    per = contract_imbalance_prices(_contracts(60, 2), _isp_prices(8, missing=5), 15)
    assert per.get_column(LONG_PRICE).to_list() == [1.5, None]
    assert per.get_column(SHORT_PRICE).to_list() == [31.5, None]


def test_published_prices_replace_the_proxy_only_where_they_exist() -> None:
    cfg = load_backtest_config(CONFIG)
    day = synthetic_day(n_contracts=4, trades_per_contract=20)
    published = np.array([5.0, np.nan, -3.0, 7.0])
    day = type(day)(
        **{
            **day.__dict__,
            "imbalance_long_price": published,
            "imbalance_short_price": published + 40,
        }
    )
    short, long_, short_proxy, long_proxy = imbalance_prices(day, cfg)
    assert long_[0] == 5.0
    assert long_[2] == -3.0
    assert short[3] == 47.0
    ref = day.id1_gct[1] if np.isfinite(day.id1_gct[1]) else day.da_price[1]
    premium = cfg.settlement.imbalance_premium_eur_mwh
    assert long_[1] == pytest.approx(min(day.da_price[1], ref) - premium)
    assert short[1] == pytest.approx(max(day.da_price[1], ref) + premium)
    assert long_proxy.tolist() == [0.0, 1.0, 0.0, 0.0]
    assert short_proxy.tolist() == [0.0, 1.0, 0.0, 0.0]


def test_without_published_prices_everything_is_proxy() -> None:
    cfg = load_backtest_config(CONFIG)
    day = synthetic_day(n_contracts=4, trades_per_contract=20)
    _, _, short_proxy, long_proxy = imbalance_prices(day, cfg)
    assert short_proxy.tolist() == [1.0] * 4
    assert long_proxy.tolist() == [1.0] * 4


# Forecast revisions ----------------------------------------------------------------------------


def _forecasts(
    hours: list[dt.datetime], d1: dict[str, float], h3: dict[str, float]
) -> pl.DataFrame:
    cfg = load_analytics_config(CONFIG).fundamentals
    assert cfg is not None
    rows = []
    for series, (name_d1, name_h3) in {
        "demand": cfg.demand,
        "wind": cfg.wind,
        "solar": cfg.solar,
    }.items():
        for ts in hours:
            rows.append({"indicator": name_d1, "ts_utc": ts, "value": d1[series]})
            rows.append({"indicator": name_h3, "ts_utc": ts, "value": h3[series]})
    return pl.DataFrame(
        rows,
        schema={"indicator": pl.String, "ts_utc": pl.Datetime("us", "UTC"), "value": pl.Float64},
    )


def test_revisions_are_h3_minus_d1_in_gw_and_residual_load() -> None:
    cfg = load_analytics_config(CONFIG).fundamentals
    assert cfg is not None
    hour = dt.datetime(2026, 3, 30, 10, tzinfo=UTC)
    table = _forecasts(
        [hour],
        {"demand": 30_000.0, "wind": 8_000.0, "solar": 12_000.0},
        {"demand": 31_000.0, "wind": 6_500.0, "solar": 12_500.0},
    )
    rev = fundamentals.hourly_revisions(table, cfg).row(0, named=True)
    assert rev["demand_rev_gw"] == pytest.approx(1.0)
    assert rev["wind_rev_gw"] == pytest.approx(-1.5)
    assert rev["solar_rev_gw"] == pytest.approx(0.5)
    assert rev[fundamentals.RESIDUAL] == pytest.approx(1.0 + 1.5 - 0.5)


def test_each_quarter_hour_takes_its_delivery_hours_revision() -> None:
    hour = dt.datetime(2026, 3, 30, 10, tzinfo=UTC)
    revisions = pl.DataFrame(
        {
            fundamentals.HOUR: [hour],
            **{c: [0.1] for c in fundamentals.REVISIONS},
            fundamentals.RESIDUAL: [2.0],
        },
        schema_overrides={fundamentals.HOUR: pl.Datetime("us", "UTC")},
    )
    starts = [hour + dt.timedelta(minutes=15 * i) for i in range(5)]
    contracts = pl.DataFrame(
        {
            "delivery_date": [dt.date(2026, 3, 30)] * 5,
            "delivery_start_utc": starts,
            "gate_closure_utc": [s - dt.timedelta(hours=1) for s in starts],
            "month": [dt.date(2026, 3, 1)] * 5,
            "hour_local": [12] * 5,
            fundamentals.SPREAD: [1.0, 2.0, 3.0, 4.0, 5.0],
        },
        schema_overrides={
            "delivery_start_utc": pl.Datetime("us", "UTC"),
            "gate_closure_utc": pl.Datetime("us", "UTC"),
        },
    )
    obs = fundamentals.observations(contracts, revisions, dt.date(2026, 3, 1))
    assert obs.height == 4  # the fifth quarter-hour is in the next hour, without a revision
    assert obs.get_column(fundamentals.RESIDUAL).to_list() == [2.0] * 4
    made = obs.get_column(fundamentals.FORECAST_MADE).to_list()
    assert made == [hour - dt.timedelta(minutes=fundamentals.H3_LEAD_MINUTES)] * 4


def test_walk_forward_fits_only_on_earlier_months() -> None:
    rng = np.random.default_rng(1)
    months = [dt.date(2026, m, 1) for m in (1, 2, 3, 4)]
    rows = []
    for month in months:
        slope = 10.0 if month < dt.date(2026, 4, 1) else -10.0  # April breaks the relationship
        mid = dt.datetime.combine(month.replace(day=15), dt.time(12), tzinfo=UTC)
        for x in rng.normal(0, 1, 200):
            rows.append(
                {
                    "month": month,
                    "gate_closure_utc": mid,
                    fundamentals.FORECAST_MADE: mid - dt.timedelta(hours=2),
                    fundamentals.RESIDUAL: x,
                    fundamentals.TARGET: slope * x,
                }
            )
    obs = pl.DataFrame(rows)
    predicted = fundamentals.walk_forward(obs, (fundamentals.RESIDUAL,), 2)
    assert sorted(predicted.get_column("month").unique().to_list()) == months[2:]
    april = predicted.filter(pl.col("month") == months[3])
    ratio = (april.get_column("y_hat_eur_mwh") / april.get_column(fundamentals.RESIDUAL)).to_numpy()
    np.testing.assert_allclose(ratio, 10.0, rtol=1e-9)  # April's own -10 is never seen
