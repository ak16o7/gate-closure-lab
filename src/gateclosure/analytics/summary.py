"""Phase 2 statistics: the metrics for results.json and the table behind each chart.

Every metric covers a stated window of complete delivery days and carries its N. Estimates
carry a 95% percentile interval from the block bootstrap over delivery days (SPEC 6).
Fitted models are scored out of sample only, walk-forward by month.
"""

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Self

import numpy as np
import polars as pl
from numpy.typing import NDArray

from gateclosure.analytics import auctions, efficiency, fundamentals, outside_option
from gateclosure.analytics.collect import Aggregates
from gateclosure.analytics.concentration import bucket_labels
from gateclosure.analytics.config import AnalyticsConfig
from gateclosure.analytics.coupling import REGIMES
from gateclosure.analytics.indices import INDICES
from gateclosure.report.results import ConfidenceInterval, Metric, Window
from gateclosure.stats.bootstrap import (
    BootstrapConfig,
    FloatArray,
    UndefinedStatisticError,
    bootstrap,
    mean_of_days,
    pooled_quantile,
    ratio_of_sums,
    std_from_moments,
)

Statistic = Callable[[FloatArray], FloatArray]
SPREAD = "id3_gct_minus_da_eur_mwh"
DAY = "delivery_date"
CHART_DEFINED_SHARE = 0.5


@dataclass(frozen=True)
class Summary:
    metrics: dict[str, Metric]
    tables: dict[str, pl.DataFrame]


class DayWindow:
    """A window of delivery days: aligns per-day values to it and bootstraps over it."""

    def __init__(self, days: Sequence[dt.date], boot: BootstrapConfig) -> None:
        if not days:
            raise UndefinedStatisticError("a window needs at least one delivery day")
        self.days = sorted(days)
        self.boot = boot
        self._index = {d: i for i, d in enumerate(self.days)}
        self._frame = pl.DataFrame({DAY: self.days}, schema={DAY: pl.Date()})

    @property
    def n(self) -> int:
        return len(self.days)

    @property
    def window(self) -> Window:
        return Window(start=self.days[0], end=self.days[-1])

    def subset(self, days: Sequence[dt.date]) -> Self:
        return type(self)(sorted(set(days)), self.boot)

    def of(self, frame: pl.DataFrame) -> Self:
        return self.subset(frame.get_column(DAY).unique().to_list())

    def sums(self, frame: pl.DataFrame, *columns: str) -> list[FloatArray]:
        """Per-day sums of `columns`, one value per day of the window (0 where absent)."""
        summed = frame.group_by(DAY).agg(pl.col(c).cast(pl.Float64).sum() for c in columns)
        joined = self._frame.join(summed, on=DAY, how="left").sort(DAY).fill_null(0.0)
        return [joined.get_column(c).to_numpy() for c in columns]

    def positions(self, frame: pl.DataFrame) -> NDArray[np.int64]:
        days = frame.get_column(DAY).to_list()
        return np.array([self._index[d] for d in days], dtype=np.int64)

    def matrix(self, frame: pl.DataFrame, value: str, column: str, width: int) -> FloatArray:
        """(n_days, width) per-day sums of `value` by integer `column` in [0, width)."""
        inside = frame.filter((pl.col(column) >= 0) & (pl.col(column) < width))
        out = np.zeros((self.n, width))
        np.add.at(
            out,
            (self.positions(inside), inside.get_column(column).to_numpy().astype(np.int64)),
            inside.get_column(value).cast(pl.Float64).to_numpy(),
        )
        return out

    def metric(
        self,
        statistic: Statistic,
        *,
        unit: str,
        note: str = "",
        n_counts: str = "delivery days",
    ) -> Metric:
        try:
            est = bootstrap(statistic, self.n, self.boot)
        except UndefinedStatisticError as error:
            raise UndefinedStatisticError(f"{(note or unit).rstrip('.')}: {error}") from error
        return Metric(
            value=est.value,
            unit=unit,
            n=self.n,
            n_counts=n_counts,
            window=self.window,
            ci=ConfidenceInterval(
                low=est.low,
                high=est.high,
                level=est.level,
                n_resamples=est.n_resamples,
                seed=est.seed,
                block_days=est.block_days,
            ),
            note=note,
        )

    def interval(self, statistic: Statistic) -> tuple[float | None, float | None, float | None]:
        """Point and interval for chart tables. All None where the statistic is undefined.

        A sparse cell (say, a bucket far from gate closure that trades on few days) keeps its
        band as long as at least half of the resamples define it.
        """
        try:
            est = bootstrap(statistic, self.n, self.boot, min_defined_share=CHART_DEFINED_SHARE)
        except UndefinedStatisticError:
            return None, None, None
        return est.value, est.low, est.high


def skill(model: FloatArray, zero: FloatArray) -> Statistic:
    """1 - sum(model loss) / sum(zero-forecast loss): out-of-sample R^2 for squared losses."""
    return lambda w: 1.0 - (w @ model) / (w @ zero)


def slope(
    n: FloatArray, sx: FloatArray, sy: FloatArray, sxy: FloatArray, sxx: FloatArray
) -> Statistic:
    """OLS slope of y on x from per-day sums."""

    def statistic(w: FloatArray) -> FloatArray:
        nn, x, y = w @ n, w @ sx, w @ sy
        return (nn * (w @ sxy) - x * y) / (nn * (w @ sxx) - x**2)

    return statistic


def ratio(top: Statistic, bottom: Statistic) -> Statistic:
    return lambda w: top(w) / bottom(w)


# A. Term structure -------------------------------------------------------------------------


def term_structure(agg: Aggregates, cfg: AnalyticsConfig, d: DayWindow) -> Summary:
    width = cfg.term_structure.bucket_minutes
    horizon = cfg.term_structure.horizon_minutes // width
    vol = agg.volume
    by_axis = {axis: vol.filter(pl.col("axis") == axis) for axis in ("gct", "delivery")}
    energy, trades = d.sums(by_axis["gct"], "energy_mwh", "trades")
    # Matrices reach far enough for any trade (a contract trades for at most about 33 hours).
    span = max(int(vol.get_column("bucket").cast(pl.Int64).max() or 0) + 1, horizon)  # type: ignore[arg-type]
    e = {a: d.matrix(f, "energy_mwh", "bucket", span) for a, f in by_axis.items()}
    t = {a: d.matrix(f, "trades", "bucket", span) for a, f in by_axis.items()}
    mom = {
        a: {
            k: d.matrix(agg.change_moments.filter(pl.col("axis") == a), k, "bucket", span)
            for k in ("n", "sum", "sum_sq", "sum_abs")
        }
        for a in by_axis
    }

    def last(axis: str, minutes: int, source: dict[str, FloatArray]) -> FloatArray:
        return source[axis][:, : minutes // width].sum(axis=1)

    def moments_between(axis: str, lo: int, hi: int) -> tuple[FloatArray, ...]:
        m = mom[axis]
        cols = slice(lo // width, hi // width)
        return tuple(m[k][:, cols].sum(axis=1) for k in ("n", "sum", "sum_sq", "sum_abs"))

    late = moments_between("gct", *cfg.term_structure.late_window_minutes)
    early = moments_between("gct", *cfg.term_structure.early_window_minutes)
    std_late = std_from_moments(late[0], late[1], late[2])
    std_early = std_from_moments(early[0], early[1], early[2])
    lo_l, hi_l = cfg.term_structure.late_window_minutes
    lo_e, hi_e = cfg.term_structure.early_window_minutes
    vol_note = "All timed trades, each counted once. Ambiguous DST stamps excluded."
    chg_note = (
        f"Change of the {width}-minute VWAP of a contract between adjacent traded buckets, "
        "trades with an ES leg. Std over all changes in the window."
    )
    metrics = {
        "analytics.term.trades_in_window": Metric(
            value=float(trades.sum()),
            unit="trades",
            n=d.n,
            n_counts="delivery days",
            window=d.window,
            note=vol_note,
        ),
        "analytics.term.share_volume_last_15min_before_gct": d.metric(
            ratio_of_sums(last("gct", 15, e), energy), unit="share of volume", note=vol_note
        ),
        "analytics.term.share_volume_last_60min_before_gct": d.metric(
            ratio_of_sums(last("gct", 60, e), energy), unit="share of volume", note=vol_note
        ),
        "analytics.term.share_volume_last_30min_before_gct": d.metric(
            ratio_of_sums(last("gct", 30, e), energy), unit="share of volume", note=vol_note
        ),
        "analytics.term.share_trades_last_60min_before_gct": d.metric(
            ratio_of_sums(last("gct", 60, t), trades), unit="share of trades", note=vol_note
        ),
        "analytics.term.share_volume_last_60min_before_delivery": d.metric(
            ratio_of_sums(last("delivery", 60, e), energy),
            unit="share of volume",
            note=vol_note + " Window [start - 60 min, start), the EPEX-style last hour.",
        ),
        "analytics.term.share_volume_last_120min_before_delivery": d.metric(
            ratio_of_sums(last("delivery", 120, e), energy), unit="share of volume", note=vol_note
        ),
        f"analytics.term.std_5min_change_{lo_l}_{hi_l}min_before_gct": d.metric(
            std_late, unit="EUR/MWh", note=chg_note
        ),
        f"analytics.term.std_5min_change_{lo_e}_{hi_e}min_before_gct": d.metric(
            std_early, unit="EUR/MWh", note=chg_note
        ),
        f"analytics.term.mean_abs_5min_change_{lo_l}_{hi_l}min_before_gct": d.metric(
            ratio_of_sums(late[3], late[0]),
            unit="EUR/MWh",
            note=chg_note.replace("std over", "mean absolute value over"),
        ),
        f"analytics.term.mean_abs_5min_change_{lo_e}_{hi_e}min_before_gct": d.metric(
            ratio_of_sums(early[3], early[0]),
            unit="EUR/MWh",
            note=chg_note.replace("std over", "mean absolute value over"),
        ),
        "analytics.term.std_5min_change_late_to_early_ratio": d.metric(
            ratio(std_late, std_early),
            unit="ratio",
            note=f"Std in [{lo_l}, {hi_l}) min over std in [{lo_e}, {hi_e}) min before GC.",
        ),
    }
    rows = []
    for axis in by_axis:
        for b in range(horizon):
            share = d.interval(ratio_of_sums(e[axis][:, b], energy))
            n_changes = float(mom[axis]["n"][:, b].sum())
            std = (
                d.interval(
                    std_from_moments(
                        mom[axis]["n"][:, b], mom[axis]["sum"][:, b], mom[axis]["sum_sq"][:, b]
                    )
                )
                if (mom[axis]["n"][:, b] > 0).sum() >= 2
                else (None, None, None)
            )
            rows.append(
                {
                    "axis": axis,
                    "minutes_from": b * width,
                    "minutes_to": (b + 1) * width,
                    "share_volume": share[0],
                    "share_volume_low": share[1],
                    "share_volume_high": share[2],
                    "trades_per_day": float(t[axis][:, b].mean()),
                    "std_change_eur_mwh": std[0],
                    "std_change_low": std[1],
                    "std_change_high": std[2],
                    "mean_abs_change_eur_mwh": (
                        float(mom[axis]["sum_abs"][:, b].sum() / n_changes) if n_changes else None
                    ),
                    "changes": n_changes,
                }
            )
    return Summary(metrics, {"term_structure": pl.DataFrame(rows)})


# B. Indices --------------------------------------------------------------------------------


def _quantiles(frame: pl.DataFrame, column: str, qs: Sequence[float]) -> dict[str, float]:
    s = frame.get_column(column)
    return {
        f"p{round(q * 100):02d}": float(s.quantile(q, interpolation="lower") or np.nan) for q in qs
    }


def spread_metrics(
    frame: pl.DataFrame, d: DayWindow, threshold: float, prefix: str, suffix: str, note: str
) -> dict[str, Metric]:
    s = frame.get_column(SPREAD).to_numpy()
    pos = d.positions(frame)
    flagged = frame.with_columns(
        pl.lit(1.0).alias("one"), (pl.col(SPREAD).abs() > threshold).cast(pl.Float64).alias("above")
    )
    total, count, above = d.sums(flagged, SPREAD, "one", "above")
    n_note = f"{note} {frame.height:,} contracts."
    metrics = {
        f"{prefix}median_abs_id3_gct_minus_da{suffix}": d.metric(
            pooled_quantile(np.abs(s), pos, 0.5), unit="EUR/MWh", note=n_note
        ),
        f"{prefix}mean_id3_gct_minus_da{suffix}": d.metric(
            ratio_of_sums(total, count), unit="EUR/MWh", note=n_note
        ),
        f"{prefix}share_abs_id3_gct_minus_da_above_{threshold:g}{suffix}": d.metric(
            ratio_of_sums(above, count), unit="share of contracts", note=n_note
        ),
    }
    for q in (0.01, 0.05, 0.95, 0.99):
        metrics[f"{prefix}p{round(q * 100):02d}_id3_gct_minus_da{suffix}"] = d.metric(
            pooled_quantile(s, pos, q), unit="EUR/MWh", note=n_note
        )
    return metrics


def index_summary(agg: Aggregates, cfg: AnalyticsConfig, d: DayWindow) -> Summary:
    c = agg.contracts.with_columns(
        pl.lit(1.0).alias("one"),
        *(
            pl.col(f"{i}_eur_mwh").is_not_null().cast(pl.Float64).alias(f"{i}_defined")
            for i in INDICES
        ),
    )
    (contracts,) = d.sums(c, "one")
    (full_energy,) = d.sums(c, "idfull_energy_mwh")
    metrics: dict[str, Metric] = {}
    coverage_rows = []
    for name in INDICES:
        defined, energy = d.sums(c, f"{name}_defined", f"{name}_energy_mwh")
        cov = d.metric(
            ratio_of_sums(defined, contracts),
            unit="share of contracts",
            note=f"Contracts with at least one trade in the {name} window. {c.height:,} contracts.",
        )
        share = d.interval(ratio_of_sums(energy, full_energy))
        metrics[f"analytics.indices.coverage_{name}"] = cov
        metrics[f"analytics.indices.share_volume_in_{name}_window"] = d.metric(
            ratio_of_sums(energy, full_energy),
            unit="share of volume",
            note=f"Volume traded inside the {name} window over all timed volume of ES contracts.",
        )
        coverage_rows.append(
            {
                "index": name,
                "share_contracts_defined": cov.value,
                "low": cov.ci.low if cov.ci else None,
                "high": cov.ci.high if cov.ci else None,
                "share_volume_in_window": share[0],
            }
        )
    threshold = cfg.indices.spread_threshold_eur_mwh
    start15 = cfg.da_quarter_hour_start
    spread = c.filter(pl.col(SPREAD).is_not_null())
    quarter = spread.filter(pl.col(DAY) >= start15)
    hourly = spread.filter(pl.col(DAY) < start15)
    metrics |= spread_metrics(
        quarter,
        d.of(quarter),
        threshold,
        "analytics.indices.",
        "",
        "15-minute day-ahead regime. ES contracts with an ID3_gct and a day-ahead price.",
    )
    if hourly.height:
        metrics |= spread_metrics(
            hourly,
            d.of(hourly),
            threshold,
            "analytics.indices.",
            "_hourly_da",
            "Hourly day-ahead regime: each quarter-hour against its hour's day-ahead price.",
        )
    qs = (0.1, 0.25, 0.5, 0.75, 0.9)
    by_hour = [
        {
            "hour_local": h,
            "contracts": g.height,
            **_quantiles(g, SPREAD, qs),
            "share_abs_above": float(g.select((pl.col(SPREAD).abs() > threshold).mean()).item()),
        }
        for (h,), g in sorted(quarter.group_by("hour_local"), key=lambda kv: kv[0][0])
    ]
    by_month = (
        spread.group_by("month")
        .agg(
            pl.len().alias("contracts"),
            pl.col(SPREAD).abs().median().alias("median_abs_eur_mwh"),
            (pl.col(SPREAD).abs() > threshold).mean().alias("share_abs_above"),
            pl.col("da_period_minutes").max().alias("da_period_minutes"),
        )
        .sort("month")
    )
    tables = {
        "index_coverage": pl.DataFrame(coverage_rows),
        "spread_by_hour": pl.DataFrame(by_hour),
        "spread_by_month": by_month,
    }
    return Summary(metrics, tables)


# C. Efficiency -----------------------------------------------------------------------------


def efficiency_summary(agg: Aggregates, cfg: AnalyticsConfig, d: DayWindow) -> Summary:
    metrics: dict[str, Metric] = {}
    rows = []
    for tau, obs in agg.efficiency_obs.items():
        predicted = efficiency.walk_forward(obs, cfg.efficiency.min_train_months)
        if predicted.is_empty():
            continue
        scores = efficiency.daily_scores(predicted)
        dt_ = d.of(scores)
        sse_m, sse_0, sae_m, sae_0, hits, signed = dt_.sums(
            scores, "sse_model", "sse_zero", "sae_model", "sae_zero", "hits", "signed"
        )
        note = (
            f"Decision at GC - {tau} min. {predicted.height:,} contracts out of sample, "
            f"walk-forward by month after {cfg.efficiency.min_train_months} training months."
        )
        r2 = dt_.metric(skill(sse_m, sse_0), unit="R^2 vs zero forecast", note=note)
        mae = dt_.metric(skill(sae_m, sae_0), unit="1 - MAE/MAE(zero)", note=note)
        hit = dt_.metric(ratio_of_sums(hits, signed), unit="share of signs right", note=note)
        constant = efficiency.daily_scores(
            efficiency.walk_forward(obs, cfg.efficiency.min_train_months, intercept_only=True)
        )
        c_hits, c_signed = dt_.sums(constant, "hits", "signed")
        mean_only = dt_.metric(
            ratio_of_sums(c_hits, c_signed),
            unit="share of signs right",
            note=f"Benchmark: training-mean forecast (constant drift). {note}",
        )
        metrics[f"analytics.efficiency.hit_rate_mean_only_tau_{tau}min"] = mean_only
        metrics[f"analytics.efficiency.oos_r2_tau_{tau}min"] = r2
        metrics[f"analytics.efficiency.mae_skill_tau_{tau}min"] = mae
        metrics[f"analytics.efficiency.hit_rate_tau_{tau}min"] = hit
        rows.append(
            {
                "tau_minutes": tau,
                "contracts": predicted.height,
                "test_days": dt_.n,
                "test_start": dt_.days[0],
                "test_end": dt_.days[-1],
                **{f"r2_{k}": v for k, v in _triple(r2).items()},
                **{f"hit_{k}": v for k, v in _triple(hit).items()},
                **{f"mae_skill_{k}": v for k, v in _triple(mae).items()},
                **{f"hit_mean_only_{k}": v for k, v in _triple(mean_only).items()},
            }
        )
    return Summary(metrics, {"efficiency": pl.DataFrame(rows)})


def _triple(m: Metric) -> dict[str, float | None]:
    return {
        "value": m.value,
        "low": m.ci.low if m.ci else None,
        "high": m.ci.high if m.ci else None,
    }


# F. Fundamentals ---------------------------------------------------------------------------

FUNDAMENTAL_LABELS = {
    fundamentals.RESIDUAL: "residual load (demand - wind - solar)",
    "demand_rev_gw": "demand",
    "wind_rev_gw": "wind",
    "solar_rev_gw": "solar PV",
}


def fundamentals_summary(agg: Aggregates, cfg: AnalyticsConfig, d: DayWindow) -> Summary:
    """Out-of-sample R^2 of forecast revisions for ID3_gct - DA, slopes, and a binned table."""
    f_cfg = cfg.fundamentals
    if f_cfg is None or agg.revisions is None:
        return Summary({}, {})
    all_obs = fundamentals.observations(agg.contracts, agg.revisions, cfg.da_quarter_hour_start)
    obs = fundamentals.scored(all_obs)
    if obs.is_empty():
        return Summary({}, {})
    k = f_cfg.min_train_months
    metrics: dict[str, Metric] = {}
    mean_only = efficiency.daily_scores(fundamentals.walk_forward(all_obs, (), k))
    for name, features in fundamentals.MODELS.items():
        predicted = fundamentals.walk_forward(all_obs, features, k)
        if predicted.is_empty():
            continue
        scores = efficiency.daily_scores(predicted)
        dt_ = d.of(scores)
        sse_m, sse_0 = dt_.sums(scores, "sse_model", "sse_zero")
        (sse_c,) = dt_.sums(mean_only, "sse_model")
        what = ", ".join(FUNDAMENTAL_LABELS[f] for f in features)
        note = (
            f"ID3_gct - DA on forecast revisions H+3 - D+1 ({what}). {predicted.height:,} "
            f"contracts out of sample, walk-forward by month after {k} training months."
        )
        metrics[f"analytics.fundamentals.oos_r2_{name}"] = dt_.metric(
            skill(sse_m, sse_0), unit="R^2 vs zero forecast", note=note
        )
        metrics[f"analytics.fundamentals.oos_r2_vs_mean_{name}"] = dt_.metric(
            skill(sse_m, sse_c), unit="R^2 vs training mean", note=note
        )
    dw = d.of(obs)
    sums = obs.with_columns(pl.lit(1.0).alias("one"))
    for column in (fundamentals.RESIDUAL, *fundamentals.REVISIONS):
        x, y = pl.col(column), pl.col(fundamentals.TARGET)
        frame = sums.with_columns((x * y).alias("xy"), (x * x).alias("xx"))
        n, sx, sy, sxy, sxx = dw.sums(frame, "one", column, fundamentals.TARGET, "xy", "xx")
        metrics[f"analytics.fundamentals.slope_{column.removesuffix('_gw')}"] = dw.metric(
            slope(n, sx, sy, sxy, sxx),
            unit="EUR/MWh per GW",
            note=(
                f"OLS slope of ID3_gct - DA on the {FUNDAMENTAL_LABELS[column]} forecast "
                f"revision H+3 - D+1 alone. {obs.height:,} contracts."
            ),
        )
    (n_all,) = dw.sums(sums, "one")
    (spread,) = dw.sums(sums, fundamentals.TARGET)
    metrics["analytics.fundamentals.mean_id3_gct_minus_da_eur_mwh"] = dw.metric(
        ratio_of_sums(spread, n_all),
        unit="EUR/MWh",
        note=f"Mean ID3_gct - DA over the {obs.height:,} contracts with forecast revisions.",
    )
    abs_rev = sums.with_columns(pl.col(fundamentals.RESIDUAL).abs().alias("abs_rev"))
    (abs_sum,) = dw.sums(abs_rev, "abs_rev")
    metrics["analytics.fundamentals.mean_abs_residual_revision_gw"] = dw.metric(
        ratio_of_sums(abs_sum, n_all),
        unit="GW",
        note="Mean |residual-load revision H+3 - D+1| per contract hour.",
    )
    edges = f_cfg.bin_edges_gw
    bins = fundamentals.binned(sums, edges)
    rows = []
    for b in range(len(edges) + 1):
        inside = bins.filter(pl.col("bin") == b)
        lo = edges[b - 1] if b > 0 else None
        hi = edges[b] if b < len(edges) else None
        if inside.is_empty():
            continue
        cnt, tot = dw.sums(inside, "one", fundamentals.TARGET)
        value, low, high = dw.interval(ratio_of_sums(tot, cnt))
        rows.append(
            {
                "bin_low_gw": lo,
                "bin_high_gw": hi,
                "contracts": inside.height,
                "days": inside.get_column(DAY).n_unique(),
                "mean_residual_revision_gw": inside.get_column(fundamentals.RESIDUAL).mean(),
                "mean_id3_gct_minus_da_eur_mwh": value,
                "low": low,
                "high": high,
            }
        )
    return Summary(metrics, {"fundamentals": pl.DataFrame(rows)})


# H. Outside option ---------------------------------------------------------------------------


def outside_option_summary(agg: Aggregates, cfg: AnalyticsConfig, d: DayWindow) -> Summary:
    """What staying short or long into imbalance settlement cost against closing late."""
    o_cfg = cfg.outside_option
    if o_cfg is None or agg.outside is None or agg.outside.is_empty():
        return Summary({}, {})
    o = outside_option
    ref = o_cfg.reference_index.upper().replace("_GCT", "_gct")
    p = "analytics.outside."
    priced = agg.outside.with_columns(pl.lit(1.0).alias("one"))
    late = priced.filter(pl.col(o.DEFINED) > 0).with_columns(
        (pl.col(o.SHORT_COST) < 0).cast(pl.Float64).alias("short_cheaper"),
        (pl.col(o.LONG_COST) < 0).cast(pl.Float64).alias("long_better"),
    )
    da, dl = d.of(priced), d.of(late)
    metrics: dict[str, Metric] = {}
    one, defined, dual, single = da.sums(priced, "one", o.DEFINED, o.DUAL, o.SINGLE)
    base = f"{priced.height:,} quarter-hour contracts with both imbalance prices."
    metrics[p + "late_price_defined_share"] = da.metric(
        ratio_of_sums(defined, one),
        unit="share of contracts",
        note=f"Contracts with {ref} defined. {base}",
    )
    metrics[p + "mean_dual_spread_eur_mwh"] = da.metric(
        ratio_of_sums(dual, one),
        unit="EUR/MWh",
        note=f"Mean short price - long price. {base}",
    )
    metrics[p + "share_single_price"] = da.metric(
        ratio_of_sums(single, one),
        unit="share of contracts",
        note=(
            f"Short and long price within {o_cfg.single_price_tolerance_eur_mwh:g} EUR/MWh. {base}"
        ),
    )
    n_l, short, long_, cheaper, better = dl.sums(
        late, "one", o.SHORT_COST, o.LONG_COST, "short_cheaper", "long_better"
    )
    what = f"{late.height:,} quarter-hour contracts with {ref} and both imbalance prices."
    for side, column, total, count in (
        ("short", o.SHORT_COST, short, cheaper),
        ("long", o.LONG_COST, long_, better),
    ):
        meaning = (
            f"short imbalance price - {ref}" if side == "short" else f"{ref} - long imbalance price"
        )
        metrics[f"{p}mean_{side}_cost_eur_mwh"] = dl.metric(
            ratio_of_sums(total, n_l), unit="EUR/MWh", note=f"Mean {meaning}. {what}"
        )
        values = late.get_column(column).to_numpy()
        for q in (0.05, 0.5, 0.95):
            metrics[f"{p}p{round(q * 100):02d}_{side}_cost_eur_mwh"] = dl.metric(
                pooled_quantile(values, dl.positions(late), q),
                unit="EUR/MWh",
                note=f"Pooled {q:.0%} quantile of {meaning}. {what}",
            )
        label = "short_cheaper" if side == "short" else "long_better"
        metrics[f"{p}share_{label}"] = dl.metric(
            ratio_of_sums(count, n_l),
            unit="share of contracts",
            note=f"Share with {meaning} < 0, where staying {side} beat closing late. {what}",
        )
    rows = []
    for hour in sorted(late.get_column("hour_local").unique().to_list()):
        g = late.filter(pl.col("hour_local") == hour)
        dh = dl.of(g)
        cnt, s_tot, l_tot, s_ch, l_be = dh.sums(
            g, "one", o.SHORT_COST, o.LONG_COST, "short_cheaper", "long_better"
        )
        s_v, s_lo, s_hi = dh.interval(ratio_of_sums(s_tot, cnt))
        l_v, l_lo, l_hi = dh.interval(ratio_of_sums(l_tot, cnt))
        rows.append(
            {
                "hour_local": hour,
                "contracts": g.height,
                "days": dh.n,
                "short_cost_eur_mwh": s_v,
                "short_low": s_lo,
                "short_high": s_hi,
                "long_cost_eur_mwh": l_v,
                "long_low": l_lo,
                "long_high": l_hi,
                "share_short_cheaper": float(s_ch.sum() / cnt.sum()),
                "share_long_better": float(l_be.sum() / cnt.sum()),
            }
        )
    return Summary(metrics, {"outside_option": pl.DataFrame(rows)})


# D. Auctions -------------------------------------------------------------------------------


def auction_summary(agg: Aggregates, cfg: AnalyticsConfig, d: DayWindow) -> Summary:
    a_cfg = cfg.auctions
    liq = a_cfg.liquidity_window_minutes
    j = a_cfg.jump_window_minutes
    metrics: dict[str, Metric] = {}
    profile_rows: list[pl.DataFrame] = []
    bins_rows: list[pl.DataFrame] = []
    for name in a_cfg.halts:
        a = agg.auction_contracts.filter(pl.col("auction") == name)
        if a.is_empty():
            continue
        da = d.of(a)
        key = f"analytics.auctions.{name.lower()}."
        halt_minutes = int(
            a.select(
                ((pl.col("halt_end_utc") - pl.col("halt_start_utc")).dt.total_minutes()).median()
            ).item()
        )
        e_b, e_a, pe_b, xb_b, xb_a, pxb_b = da.sums(
            a,
            "energy_before_mwh",
            "energy_after_mwh",
            "placebo_energy_before_mwh",
            "xb_energy_before_mwh",
            "xb_energy_after_mwh",
            "placebo_xb_energy_before_mwh",
        )
        per_halt = f"Covered contracts of one halt. {da.n} halts with a published clearing price."
        metrics |= {
            key + "energy_before_mwh": da.metric(
                mean_of_days(e_b),
                unit="MWh per halt",
                note=f"Last {liq} min before the halt. {per_halt}",
            ),
            key + "placebo_energy_before_mwh": da.metric(
                mean_of_days(pe_b),
                unit="MWh per halt",
                note=f"Same window {a_cfg.placebo_offset_minutes} min earlier. {per_halt}",
            ),
            key + "energy_after_mwh": da.metric(
                mean_of_days(e_a),
                unit="MWh per halt",
                note=f"First {liq} min after the halt. {per_halt}",
            ),
            key + "energy_before_to_placebo_ratio": da.metric(
                ratio_of_sums(e_b, pe_b),
                unit="ratio",
                note=f"Volume in the last {liq} min before the halt over volume in the same "
                f"window {a_cfg.placebo_offset_minutes} min earlier.",
            ),
            key + "xb_share_before": da.metric(
                ratio_of_sums(xb_b, e_b),
                unit="share of volume",
                note=f"Cross-border share in the last {liq} min before the halt.",
            ),
            key + "placebo_xb_share_before": da.metric(
                ratio_of_sums(pxb_b, pe_b),
                unit="share of volume",
                note=f"Same window {a_cfg.placebo_offset_minutes} min earlier.",
            ),
            key + "xb_share_after": da.metric(
                ratio_of_sums(xb_a, e_a),
                unit="share of volume",
                note=f"First {liq} min after the halt.",
            ),
        }
        jumps = a.filter(pl.col("jump_eur_mwh").is_not_null()).with_columns(
            pl.lit(1.0).alias("one"), (pl.col("jump_eur_mwh") ** 2).alias("sq")
        )
        placebo = a.filter(pl.col("placebo_jump_eur_mwh").is_not_null()).with_columns(
            pl.lit(1.0).alias("one"), (pl.col("placebo_jump_eur_mwh") ** 2).alias("sq")
        )
        n_j, s_j, q_j = da.sums(jumps, "one", "jump_eur_mwh", "sq")
        n_p, s_p, q_p = da.sums(placebo, "one", "placebo_jump_eur_mwh", "sq")
        std_j = std_from_moments(n_j, s_j, q_j)
        std_p = std_from_moments(n_p, s_p, q_p)
        jump_note = (
            f"VWAP in the {j} min after the halt minus VWAP in the {j} min before. "
            f"{jumps.height:,} contracts traded in both windows."
        )
        conv = jumps.filter(pl.col("gap_before_eur_mwh").is_not_null()).with_columns(
            (pl.col("gap_before_eur_mwh") * pl.col("jump_eur_mwh")).alias("xy"),
            (pl.col("gap_before_eur_mwh") ** 2).alias("xx"),
            pl.col("gap_before_eur_mwh").abs().alias("abs_gap_before"),
            pl.col("gap_after_eur_mwh").abs().alias("abs_gap_after"),
        )
        n_c, sx, sy, sxy, sxx, gb, ga = da.sums(
            conv,
            "one",
            "gap_before_eur_mwh",
            "jump_eur_mwh",
            "xy",
            "xx",
            "abs_gap_before",
            "abs_gap_after",
        )
        metrics |= {
            key + "std_jump_eur_mwh": da.metric(std_j, unit="EUR/MWh", note=jump_note),
            key + "std_placebo_jump_eur_mwh": da.metric(
                std_p,
                unit="EUR/MWh",
                note=f"Same windows {a_cfg.placebo_offset_minutes} min earlier, no halt between. "
                f"{placebo.height:,} contracts.",
            ),
            key + "jump_std_ratio_to_placebo": da.metric(
                ratio(std_j, std_p), unit="ratio", note=jump_note
            ),
            key + "mean_abs_gap_before_eur_mwh": da.metric(
                ratio_of_sums(gb, n_c),
                unit="EUR/MWh",
                note="|IDA price - VWAP before the halt|. " + jump_note,
            ),
            key + "mean_abs_gap_after_eur_mwh": da.metric(
                ratio_of_sums(ga, n_c),
                unit="EUR/MWh",
                note="|IDA price - VWAP after the halt|. " + jump_note,
            ),
            key + "convergence_slope": da.metric(
                slope(n_c, sx, sy, sxy, sxx),
                unit="EUR/MWh per EUR/MWh",
                note="Descriptive OLS slope of the jump on (IDA price - VWAP before). " + jump_note,
            ),
        }
        predicted = auctions.convergence_walk_forward(a, cfg.efficiency.min_train_months)
        if not predicted.is_empty():
            scores = efficiency.daily_scores(predicted.rename({"jump_eur_mwh": "y_eur_mwh"}))
            dp = d.of(scores)
            sse_m, sse_0, hits, signed = dp.sums(scores, "sse_model", "sse_zero", "hits", "signed")
            oos = (
                f"Jump predicted from (IDA price - VWAP before), known when trading resumes. "
                f"{predicted.height:,} contracts out of sample, walk-forward by month."
            )
            metrics[key + "convergence_oos_r2"] = dp.metric(
                skill(sse_m, sse_0), unit="R^2 vs zero forecast", note=oos
            )
            metrics[key + "convergence_hit_rate"] = dp.metric(
                ratio_of_sums(hits, signed), unit="share of signs right", note=oos
            )
        prof = (
            agg.auction_profile.filter(pl.col("auction") == name)
            .group_by("side", "minute")
            .agg(pl.col("energy_mwh").sum(), pl.col("xb_energy_mwh").sum())
            .with_columns(
                pl.when(pl.col("side") == "before")
                .then(pl.col("minute"))
                .otherwise(pl.col("minute") + halt_minutes)
                .alias("minute_from_halt_start"),
                (pl.col("energy_mwh") / da.n).alias("energy_mwh_per_halt"),
                (pl.col("xb_energy_mwh") / pl.col("energy_mwh")).alias("xb_share"),
                pl.lit(name).alias("auction"),
            )
            .sort("minute_from_halt_start")
        )
        profile_rows.append(
            prof.select("auction", "minute_from_halt_start", "energy_mwh_per_halt", "xb_share")
        )
        binned = (
            conv.with_columns(
                pl.col("gap_before_eur_mwh")
                .bin_ranks(a_cfg.convergence_bins, labels=False)
                .cast(pl.Int32)
                .alias("bin")
            )
            .group_by("bin")
            .agg(
                pl.len().alias("contracts"),
                pl.col("gap_before_eur_mwh").mean(),
                pl.col("jump_eur_mwh").mean(),
            )
            .sort("bin")
            .with_columns(pl.lit(name).alias("auction"))
        )
        bins_rows.append(binned)
    tables = {
        "auction_profile": pl.concat(profile_rows) if profile_rows else pl.DataFrame(),
        "auction_convergence": pl.concat(bins_rows) if bins_rows else pl.DataFrame(),
    }
    return Summary(metrics, tables)


# E. Coupling -------------------------------------------------------------------------------


def coupling_summary(agg: Aggregates, cfg: AnalyticsConfig, d: DayWindow) -> Summary:
    c_cfg = cfg.coupling
    f = agg.flows.with_columns(
        pl.lit(1.0).alias("one"),
        *(pl.col("regime").eq(r).cast(pl.Float64).alias(r) for r in REGIMES),
    )
    df = d.of(f)
    (n,) = df.sums(f, "one")
    note = (
        f"Per contract, share of its volume with one blank side (a counterparty outside "
        f"MIBEL). {f.height:,} traded contracts."
    )
    thresholds = {
        "isolated": f"below {c_cfg.isolated_below:g}",
        "mixed": f"from {c_cfg.isolated_below:g} to below {c_cfg.coupled_from:g}",
        "coupled": f"{c_cfg.coupled_from:g} or more",
    }
    metrics: dict[str, Metric] = {}
    for r in REGIMES:
        (k,) = df.sums(f, r)
        metrics[f"analytics.coupling.share_contracts_{r}"] = df.metric(
            ratio_of_sums(k, n),
            unit="share of contracts",
            note=f"Cross-border share {thresholds[r]}. {note}",
        )
    hours = df.matrix(f, "net_import_mwh", "hour_local", 24)
    imports = df.matrix(f, "import_mwh", "hour_local", 24)
    exports = df.matrix(f, "export_mwh", "hour_local", 24)
    for label, (h0, h1) in c_cfg.hour_blocks.items():
        block = hours[:, h0 : h1 + 1].mean(axis=1)
        metrics[f"analytics.coupling.net_import_{label}_mwh_per_hour"] = df.metric(
            mean_of_days(block),
            unit="MWh per delivery hour",
            note=f"Imports minus exports per local delivery hour {h0:02d}-{h1:02d} (inclusive), "
            "averaged over the hours.",
        )
    hour_rows = []
    for h in range(24):
        est = df.interval(mean_of_days(hours[:, h]))
        hour_rows.append(
            {
                "hour_local": h,
                "net_import_mwh": est[0],
                "low": est[1],
                "high": est[2],
                "import_mwh": float(imports[:, h].mean()),
                "export_mwh": float(exports[:, h].mean()),
            }
        )
    edges = np.linspace(0.0, 1.0, c_cfg.histogram_bins + 1)
    shares = f.get_column("xb_share").to_numpy()
    counts, _ = np.histogram(shares, bins=edges)
    histogram = pl.DataFrame(
        {
            "bin_from": edges[:-1],
            "bin_to": edges[1:],
            "contracts": counts,
            "share_contracts": counts / len(shares),
        }
    )
    # Price behaviour by regime (15-minute day-ahead regime for the spread).
    regimes = f.select("delivery_start_utc", "regime")
    spread = agg.contracts.filter(
        pl.col(SPREAD).is_not_null() & (pl.col(DAY) >= cfg.da_quarter_hour_start)
    ).join(regimes, on="delivery_start_utc")
    moments = agg.contract_change_moments.join(regimes, on="delivery_start_utc")
    regime_rows = []
    for r in REGIMES:
        sub = spread.filter(pl.col("regime") == r)
        mom = moments.filter(pl.col("regime") == r)
        row: dict[str, object] = {"regime": r, "contracts": int(f.get_column("regime").eq(r).sum())}
        if sub.height:
            ds = d.of(spread)
            m = ds.metric(
                pooled_quantile(np.abs(sub.get_column(SPREAD).to_numpy()), ds.positions(sub), 0.5),
                unit="EUR/MWh",
                note=f"|ID3_gct - DA|, 15-minute day-ahead regime. {sub.height:,} contracts.",
            )
            metrics[f"analytics.coupling.median_abs_id3_gct_minus_da_{r}"] = m
            row |= {f"median_abs_spread_{k}": v for k, v in _triple(m).items()}
        if mom.height:
            dm = d.of(moments)
            cnt, tot, sq = dm.sums(mom, "n", "sum", "sum_sq")
            m = dm.metric(
                std_from_moments(cnt, tot, sq),
                unit="EUR/MWh",
                note=f"Std of 5-minute VWAP changes in the last {cfg.indices.id3_minutes} min "
                f"before GC. {int(cnt.sum()):,} changes.",
            )
            metrics[f"analytics.coupling.std_5min_change_{r}"] = m
            row |= {f"std_change_{k}": v for k, v in _triple(m).items()}
        regime_rows.append(row)
    by_hour_regime = (
        f.group_by("hour_local")
        .agg(*(pl.col(r).mean().alias(f"share_{r}") for r in REGIMES), pl.len().alias("contracts"))
        .sort("hour_local")
    )
    tables = {
        "coupling_histogram": histogram,
        "coupling_net_by_hour": pl.DataFrame(hour_rows),
        "coupling_regimes": pl.DataFrame(regime_rows),
        "coupling_regime_by_hour": by_hour_regime,
    }
    return Summary(metrics, tables)


# F. Concentration --------------------------------------------------------------------------


def concentration_summary(agg: Aggregates, cfg: AnalyticsConfig, d: DayWindow) -> Summary:
    labels = bucket_labels(cfg.concentration.bucket_edges_minutes)
    position = {label: i for i, label in enumerate(labels)}
    hhi = agg.hhi.with_columns(
        pl.col("bucket").replace_strict(position, return_dtype=pl.Int32).alias("b")
    )
    dh = d.of(hhi)
    values = dh.matrix(hhi, "hhi", "b", len(labels))
    agents = dh.matrix(hhi, "agents", "b", len(labels))
    present = dh.matrix(hhi.with_columns(pl.lit(1.0).alias("one")), "one", "b", len(labels))
    metrics: dict[str, Metric] = {}
    rows = []
    for i, label in enumerate(labels):
        name = label.replace("-", "_").replace("+", "_plus")
        m = dh.metric(
            ratio_of_sums(values[:, i], present[:, i]),
            unit="HHI (0-10,000)",
            note=f"Mean over days of the daily HHI of agent volume traded {label} min before GC. "
            "Iberian legs only, no agent named.",
        )
        metrics[f"analytics.concentration.hhi_{name}min"] = m
        rows.append(
            {
                "bucket": label,
                **{f"hhi_{k}": v for k, v in _triple(m).items()},
                "agents_per_day": float(agents[:, i].sum() / max(present[:, i].sum(), 1.0)),
                "days": int(present[:, i].sum()),
            }
        )
    return Summary(metrics, {"concentration": pl.DataFrame(rows)})


def summarize(agg: Aggregates, cfg: AnalyticsConfig, boot: BootstrapConfig) -> Summary:
    d = DayWindow(agg.days, boot)
    parts = [
        term_structure(agg, cfg, d),
        index_summary(agg, cfg, d),
        efficiency_summary(agg, cfg, d),
        fundamentals_summary(agg, cfg, d),
        outside_option_summary(agg, cfg, d),
        auction_summary(agg, cfg, d),
        coupling_summary(agg, cfg, d),
        concentration_summary(agg, cfg, d),
    ]
    metrics: dict[str, Metric] = {}
    tables: dict[str, pl.DataFrame] = {}
    for part in parts:
        metrics |= part.metrics
        tables |= part.tables
    return Summary(metrics, tables)
