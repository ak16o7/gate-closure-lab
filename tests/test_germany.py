"""Phase 5 portability: German MarketSpec, EPEX adapter on a synthetic fixture, 15-min ledger."""

import datetime as dt
import zipfile
from pathlib import Path

import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from gateclosure.adapters.base import TradesAdapter
from gateclosure.adapters.epex import EpexFileError, EpexTradesAdapter, read_continuous_trades
from gateclosure.replay.ledger import LedgerError, book, legs, position, tradable
from gateclosure.schema import CANONICAL_TRADES
from gateclosure.spec import AuctionHalt, Scope, load_market_spec
from gateclosure.timeutil import TS_DTYPE

CONFIG = Path(__file__).resolve().parents[1] / "config"
FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "epex"
    / "Continuous_Trades-DE-20260615-20260616T020000000Z.csv"
)
DE = load_market_spec("DE_LU", CONFIG)
ES = load_market_spec("ES", CONFIG)
DAY = dt.date(2026, 6, 15)


def utc(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text).replace(tzinfo=dt.UTC)


# MarketSpec ------------------------------------------------------------------------------------


def test_german_spec_has_three_gate_closures_and_quarter_hour_imbalance() -> None:
    offsets = {s: DE.gate_closure_rule(DAY, s).offset_minutes for s in Scope}
    assert offsets == {Scope.CROSS_ZONAL: 60, Scope.INTRAZONAL: 30, Scope.CONTROL_AREA: 5}
    assert DE.timezone == "Europe/Berlin"
    assert DE.product_minutes(DAY) == (60, 30, 15)
    assert DE.block_leg_minutes(DAY) == (15,)
    assert DE.imbalance.settlement_period_minutes == 15
    assert "reBAP" in DE.imbalance.price_source


def test_german_idas_halt_only_cross_zonal_trading() -> None:
    assert DE.halts_on(DAY) == ()  # continuous trading as a whole never stops
    for halt in DE.auction_halts:
        assert halt.halts(Scope.CROSS_ZONAL)
        assert not halt.halts(Scope.INTRAZONAL)
        assert not halt.halts(Scope.CONTROL_AREA)
    # Spain, one NEMO: the continuous market halts outright.
    assert all(h.halts(Scope.INTRAZONAL) for h in ES.halts_on(DAY))


def test_a_full_halt_cannot_list_scopes() -> None:
    with pytest.raises(ValueError, match="halted_scopes"):
        AuctionHalt(
            name="X",
            start_local=dt.time(10),
            end_local=dt.time(10, 20),
            halts_continuous=True,
            halted_scopes=(Scope.CROSS_ZONAL,),
            delivery_day_offset=0,
            effective_from=DAY,
        )


def test_opening_is_required_only_where_configured() -> None:
    assert DE.contract_opening is None
    with pytest.raises(LookupError, match="contract_opening"):
        DE.opening()
    assert ES.opening().day_offset == -1


# EPEX adapter ----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def canonical() -> pl.DataFrame:
    return EpexTradesAdapter(DE).to_canonical(read_continuous_trades(FIXTURE))


def test_epex_adapter_satisfies_the_protocol() -> None:
    adapter: TradesAdapter = EpexTradesAdapter(DE)
    assert adapter.venue == "EPEX"


def test_epex_legs_become_canonical_trades(canonical: pl.DataFrame) -> None:
    assert canonical.schema == pl.Schema(CANONICAL_TRADES)
    rows = {r["trade_id"]: r for r in canonical.iter_rows(named=True)}
    assert sorted(rows) == ["EPEX:1001", "EPEX:1002", "EPEX:1003", "EPEX:1004", "EPEX:1005"]
    assert {r["delivery_date"] for r in rows.values()} == {DAY}
    assert not any(r["ts_ambiguous"] for r in rows.values())
    assert all(r[f"{s}_agent"] is None for r in rows.values() for s in ("buy", "sell"))

    across = rows["EPEX:1001"]  # two control areas: 30-min deadline
    assert (across["buy_area"], across["sell_area"], across["scope"]) == (
        "DE1",
        "DE2",
        "intrazonal",
    )
    assert across["gate_closure_utc"] == utc("2026-06-15T09:30:00")
    assert across["qty_mw"] == 10.0
    assert across["energy_mwh"] == 10.0
    assert across["is_cross_border"] is False
    assert across["minutes_to_gct"] == pytest.approx(77 + 56.75 / 60)

    within = rows["EPEX:1002"]  # one control area: 5-min deadline; MWh over half an hour
    assert within["scope"] == "control_area"
    assert within["gate_closure_utc"] == utc("2026-06-15T09:55:00")
    assert within["qty_mw"] == pytest.approx(4.0)

    alone = rows["EPEX:1003"]  # counterparty outside the file
    assert alone["buy_area"] is None
    assert alone["sell_area"] == "DE3"
    assert alone["is_cross_border"] is None
    assert alone["scope"] == "intrazonal"
    assert alone["is_self_trade"] is None  # flag "U": cannot be determined
    assert alone["trade_ts_utc"] == utc("2026-06-15T09:50:10.500")
    assert alone["qty_mw"] == pytest.approx(2.0)

    block = rows["EPEX:1004"]
    assert block["product_minutes"] == 120
    assert block["qty_mw"] == pytest.approx(3.0)
    assert block["gate_closure_utc"] == utc("2026-06-15T11:30:00")  # closes with its first leg

    assert rows["EPEX:1005"]["is_self_trade"] is True
    assert rows["EPEX:1005"]["minutes_to_gct"] == pytest.approx(1.0)


def test_epex_reader_accepts_the_zip_delivery(tmp_path: Path) -> None:
    archive = tmp_path / "trades.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.write(FIXTURE, FIXTURE.name)
    assert read_continuous_trades(archive).equals(read_continuous_trades(FIXTURE))


def _variant(tmp_path: Path, old: str, new: str) -> Path:
    path = tmp_path / FIXTURE.name
    text = FIXTURE.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (",EUR,10,MWH,5001", ",GBP,10,MWH,5001", "Currency"),
        (",EUR,10,MWH,5001", ",EUR,10,MW,5001", "VolumeUnit"),
        ("DE3,CONT", "DE9,CONT", "DeliveryArea"),
        ("DE1,CONT,N,N,85.5", "DE1,CONT,X,N,85.5", "UserDefinedBlock"),
        ("85.5,EUR,10,MWH,5002", "85.0,EUR,10,MWH,5002", "disagree on price"),
        ("1002,,SELL", "1002,,BUY", "same side twice"),
        (
            "2026-06-15T10:45:00Z,2026-06-15T11:00:00Z",
            "2026-06-15T10:15:00Z,2026-06-15T11:00:00Z",
            "not configured",
        ),
    ],
)
def test_epex_adapter_rejects_what_the_spec_does_not_allow(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    legs_frame = read_continuous_trades(_variant(tmp_path, old, new))
    with pytest.raises(EpexFileError, match=message):
        EpexTradesAdapter(DE).to_canonical(legs_frame)


def test_epex_reader_needs_the_file_header(tmp_path: Path) -> None:
    path = _variant(tmp_path, "# Continuous Trades", "Continuous Trades")
    with pytest.raises(EpexFileError, match="header"):
        read_continuous_trades(path)


# Ledger ----------------------------------------------------------------------------------------


def fills(rows: list[tuple[str, str, str, int, float]]) -> pl.DataFrame:
    frame = pl.DataFrame(
        rows,
        schema=["delivery_start_utc", "delivery_end_utc", "trade_ts_utc", "side", "qty_mw"],
        orient="row",
    )
    return frame.with_columns(
        pl.col(c).str.to_datetime(time_zone="UTC").cast(TS_DTYPE)
        for c in ("delivery_start_utc", "delivery_end_utc", "trade_ts_utc")
    )


OWN = fills(
    [
        ("2026-06-15T10:00:00", "2026-06-15T11:00:00", "2026-06-15T08:00:00", 1, 10.0),  # hour
        ("2026-06-15T10:30:00", "2026-06-15T11:00:00", "2026-06-15T09:00:00", -1, 4.0),  # 30 min
        ("2026-06-15T10:45:00", "2026-06-15T11:00:00", "2026-06-15T10:10:00", 1, 2.0),  # 15 min
        ("2026-06-15T12:00:00", "2026-06-15T14:00:00", "2026-06-14T16:00:00", -1, 3.0),  # block
    ]
)


def test_overlapping_products_net_per_quarter_hour() -> None:
    pos = position(OWN)
    got = {
        r["period_start_utc"].strftime("%H:%M"): r["power_mw"] for r in pos.iter_rows(named=True)
    }
    expected = {"10:00": 10.0, "10:15": 10.0, "10:30": 6.0, "10:45": 8.0}
    expected |= {f"{h:02d}:{m:02d}": -3.0 for h in (12, 13) for m in (0, 15, 30, 45)}
    assert got == expected
    assert pos.get_column("energy_mwh").sum() == pytest.approx(10 - 2 + 0.5 - 6)
    assert pos.filter(pl.col("period_start_utc") == utc("2026-06-15T10:45")).item(0, "legs") == 3


def test_position_sees_only_fills_strictly_before_as_of() -> None:
    pos = position(OWN, as_of_utc=utc("2026-06-15T09:00:00"))
    got = dict(
        zip(
            pos.get_column("period_start_utc").dt.strftime("%H:%M"),
            pos.get_column("power_mw"),
            strict=True,
        )
    )
    assert got["10:30"] == 10.0
    assert got["10:45"] == 10.0


def test_booking_rejects_fills_after_their_gate_closure() -> None:
    assert book(OWN, DE, Scope.INTRAZONAL).height == 4 + 2 + 1 + 8
    late = pl.concat(
        [
            OWN,
            fills([("2026-06-15T10:00:00", "2026-06-15T11:00:00", "2026-06-15T09:45:00", 1, 1.0)]),
        ]
    )
    with pytest.raises(LedgerError, match="after gate closure"):
        book(late, DE, Scope.INTRAZONAL)
    # Within one control area the same fill is still in time (5-min deadline).
    assert book(late, DE, Scope.CONTROL_AREA).height == 4 + 2 + 1 + 8 + 4


def test_after_the_hour_closes_its_quarter_hours_stay_tradable() -> None:
    products = OWN.select("delivery_start_utc", "delivery_end_utc").vstack(
        fills(
            [("2026-06-15T10:15:00", "2026-06-15T10:30:00", "2026-06-15T00:00:00", 1, 0.0)]
        ).select("delivery_start_utc", "delivery_end_utc")
    )
    at = utc("2026-06-15T09:40:00")
    state = tradable(products, DE, Scope.INTRAZONAL, at).sort(
        "delivery_start_utc", "delivery_end_utc"
    )
    by_product = {
        (r["delivery_start_utc"].strftime("%H:%M"), r["delivery_end_utc"].strftime("%H:%M")): r[
            "open"
        ]
        for r in state.iter_rows(named=True)
    }
    assert by_product == {
        ("10:00", "11:00"): False,  # closed 09:30
        ("10:15", "10:30"): True,  # closes 09:45
        ("10:30", "11:00"): True,
        ("10:45", "11:00"): True,
        ("12:00", "14:00"): True,
    }
    hour = tradable(products.head(1), DE, Scope.CONTROL_AREA, at).item(0, "open")
    assert hour is True  # inside one control area the hour trades until 09:55


def test_ledger_rejects_products_off_the_quarter_hour_grid() -> None:
    bad = fills([("2026-06-15T10:05:00", "2026-06-15T10:20:00", "2026-06-15T08:00:00", 1, 1.0)])
    with pytest.raises(LedgerError, match="grid"):
        legs(bad)


def test_a_german_autumn_day_has_one_hundred_quarter_hours() -> None:
    day = fills([("2026-10-24T22:00:00", "2026-10-25T23:00:00", "2026-10-24T12:00:00", 1, 1.0)])
    assert legs(day).height == 100


def test_control_area_position_from_canonical_epex_trades(canonical: pl.DataFrame) -> None:
    area = "DE1"
    own = pl.concat(
        [
            canonical.filter(pl.col("buy_area") == area).with_columns(pl.lit(1).alias("side")),
            canonical.filter(pl.col("sell_area") == area).with_columns(pl.lit(-1).alias("side")),
        ]
    ).select("delivery_start_utc", "delivery_end_utc", "trade_ts_utc", "side", "qty_mw")
    pos = position(own)
    assert pos.get_column("power_mw").to_list() == pytest.approx([10.0] * 4)


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.integers(0, 90),  # start, in quarter-hours from midnight UTC
            st.sampled_from([1, 2, 4, 8]),  # length in quarter-hours
            st.sampled_from([1, -1]),
            st.floats(0, 500, allow_nan=False),
        ),
        min_size=1,
        max_size=20,
    )
)
def test_ledger_conserves_energy(draws: list[tuple[int, int, int, float]]) -> None:
    base = dt.datetime(2026, 6, 15, tzinfo=dt.UTC)
    q = dt.timedelta(minutes=15)
    frame = pl.DataFrame(
        {
            "delivery_start_utc": [base + s * q for s, _, _, _ in draws],
            "delivery_end_utc": [base + (s + n) * q for s, n, _, _ in draws],
            "trade_ts_utc": [base - dt.timedelta(hours=1)] * len(draws),
            "side": [side for _, _, side, _ in draws],
            "qty_mw": [mw for _, _, _, mw in draws],
        }
    ).with_columns(pl.col("^.*_utc$").cast(TS_DTYPE))
    expected = sum(side * mw * n / 4 for _, n, side, mw in draws)
    assert position(frame).get_column("energy_mwh").sum() == pytest.approx(expected, abs=1e-6)
    assert legs(frame).height == sum(n for _, n, _, _ in draws)
