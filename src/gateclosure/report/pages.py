"""README.md and docs/*.md, generated from reports/results.json and config (SPEC 5).

No figure on these pages is typed by hand: statistics come from results.json, parameters from
config/*.yaml. A missing metric stops the run instead of printing a placeholder. The pages
carry no generation date, so rerunning on unchanged results reproduces them byte for byte.
The test suite checks the committed pages against the committed results.
"""

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from gateclosure.analytics.config import AnalyticsConfig, load_analytics_config
from gateclosure.flow.config import FOREIGN, FlowConfig, load_flow_config
from gateclosure.report import charts
from gateclosure.report.citations import (
    ACER_GCT_URL,
    EIC_URL,
    EPEX_SPEC_URL,
    GERMAN_SOURCES_READ_ON,
    NEMO_IDA_PACKAGE_URL,
    REBAP_URL,
)
from gateclosure.report.markdown import table
from gateclosure.report.results import Metric, Results, load_results
from gateclosure.spec import GateClosureKind, MarketSpec, Scope, load_market_spec
from gateclosure.stats.bootstrap import BootstrapConfig, load_bootstrap_config, resampling_text
from gateclosure.strategy import report as backtest_report
from gateclosure.strategy.config import (
    AssetConfig,
    BacktestConfig,
    load_asset_config,
    load_backtest_config,
)

DOCS = ("desk_memo.md", "methodology.md", "limitations.md", "porting_to_germany.md")
ESIOS_TOKEN = "ESIOS_TOKEN"
FUNDAMENTALS = "analytics.fundamentals.oos_r2_components"
REPO_URL = "https://github.com/ak16o7/gate-closure-lab"
BOUKAS_2021_DOI = "https://doi.org/10.1007/s10994-021-06020-8"
OUTSIDE = "analytics.outside."
B3_EXP = "backtest.b3_exp_minus_b3_eur_per_mw_year"
FILL_VS_LATE = "backtest.b3.fill_vs_id1_gct_eur_mwh"
UPLIFT = "backtest.uplift_b3_minus_b0_eur_per_mw_year"
UPLIFT_WINDOW = "backtest.sensitivity.taker_price.window.b3_minus_b0_eur_per_mw_year"
UPLIFT_LAST = "backtest.sensitivity.taker_price.last.b3_minus_b0_eur_per_mw_year"
PROXY_SHARE = ("backtest.b3.imbalance_proxy_mwh_per_day", "backtest.b3.imbalance_mwh_per_day")


class MissingMetricError(KeyError):
    """A page needs a metric that results.json does not hold."""


@dataclass(frozen=True)
class PageContext:
    results: Results
    asset: AssetConfig
    backtest: BacktestConfig
    analytics: AnalyticsConfig
    flow: FlowConfig
    boot: BootstrapConfig
    es: MarketSpec
    de: MarketSpec
    reports_dir: Path
    figures: frozenset[str]  # files present in reports/figures


def load_context(config_dir: Path, reports_dir: Path) -> PageContext:
    backtest = load_backtest_config(config_dir)
    figures_dir = reports_dir / "figures"
    present = (
        frozenset(p.name for p in figures_dir.iterdir()) if figures_dir.is_dir() else frozenset()
    )
    return PageContext(
        results=load_results(reports_dir / "results.json"),
        asset=load_asset_config(config_dir, backtest.asset),
        backtest=backtest,
        analytics=load_analytics_config(config_dir),
        flow=load_flow_config(config_dir),
        boot=load_bootstrap_config(config_dir),
        es=load_market_spec(backtest.reference_zone, config_dir),
        de=load_market_spec("DE_LU", config_dir),
        reports_dir=reports_dir,
        figures=present,
    )


# Formatting ------------------------------------------------------------------------------------


class _R:
    """Read metrics. Format values, intervals, N and window."""

    def __init__(self, results: Results) -> None:
        self.metrics = results.metrics

    def m(self, key: str) -> Metric:
        if key not in self.metrics:
            raise MissingMetricError(key)
        return self.metrics[key]

    def v(self, key: str) -> float:
        return self.m(key).value

    def sign(self, key: str) -> int:
        """+1 / -1 if the interval excludes zero (or, without one, the value's sign)."""
        m = self.m(key)
        low, high = (m.ci.low, m.ci.high) if m.ci else (m.value, m.value)
        return 1 if low > 0 else -1 if high < 0 else 0

    def above(self, key: str, level: float) -> bool | None:
        """True/False if the interval lies wholly above/below `level`, None if it spans it."""
        m = self.m(key)
        low, high = (m.ci.low, m.ci.high) if m.ci else (m.value, m.value)
        return True if low > level else False if high < level else None

    def n(self, key: str) -> str:
        m = self.m(key)
        return f"N = {m.n:,} {m.n_counts}"

    def window(self, key: str) -> str:
        w = self.m(key).window
        return f"{w.start} to {w.end}"

    def fmt(self, key: str, kind: str) -> tuple[str, str]:
        """(value, interval) as text. Kind: keur, share, eur, signed, mwh, plain."""
        m = self.m(key)
        f = _FORMATS[kind]
        ci = f"{f(m.ci.low)} to {f(m.ci.high)}" if m.ci else "n/a"
        return f(m.value), ci

    def text(self, key: str, kind: str, unit: str = "") -> str:
        value, ci = self.fmt(key, kind)
        unit = f" {unit}" if unit else ""
        return f"{value}{unit} (95% CI {ci}, {self.n(key)}, {self.window(key)})"


def _has(r: _R, key: str) -> bool:
    return key in r.metrics


def _versus(r: _R, key: str) -> str:
    """'24.0k more than' or '1.2k less than', for a difference in EUR/MW/yr."""
    value = r.v(key)
    return f"{_FORMATS['keur'](abs(value))} {'more' if value >= 0 else 'less'} than"


def _imbalance_settlement(r: _R, premium: float) -> str:
    """How residual imbalance was settled in this run, read from results.json."""
    proxy = f"a proxy (day-ahead or ID1_gct, whichever hurts, ± {premium:g} €/MWh)"
    proxy_key, total_key = PROXY_SHARE
    if not (_has(r, proxy_key) and _has(r, total_key)) or r.v(total_key) <= 0:
        return f"at {proxy}"
    share = r.v(proxy_key) / r.v(total_key)
    if share <= 0:
        return "at REE's published imbalance prices (e·sios, 15-minute settlement periods)"
    if share >= 1:
        return f"at {proxy}. REE's published imbalance prices were not in the store"
    return (
        "at REE's published imbalance prices (e·sios) where published and at "
        f"{proxy} for the remaining {share:.1%} of residual imbalance"
    )


def _memo_findings(r: _R) -> str:
    return "six" if _has(r, OUTSIDE + "mean_short_cost_eur_mwh") else "five"


def _count(m: Metric) -> str:
    """'1 month', '3 months': N with its unit, singular for one."""
    unit = m.n_counts[:-1] if m.n == 1 and m.n_counts.endswith("s") else m.n_counts
    return f"{m.n:,} {unit}"


def _signed(v: float) -> str:
    return "0.00" if abs(v) < 0.005 else f"{v:+.2f}"


_FORMATS: dict[str, Callable[[float], str]] = {
    "keur": lambda v: f"{v / 1000:,.1f}k",
    "share": lambda v: f"{100 * v:.1f}%",
    "eur": lambda v: f"{v:.2f}",
    "signed": _signed,
    "mwh": lambda v: f"{v:,.0f}",
    "plain": lambda v: f"{v:,.3f}",
    "ratio": lambda v: f"{v:.4f}",
}


WEAK_R2 = 0.05
SCOPE_LABELS = {
    Scope.CROSS_ZONAL: "cross-zonal",
    Scope.INTRAZONAL: "intrazonal",
    Scope.CONTROL_AREA: "within a control area",
}


def _iberian_lead(ctx: PageContext) -> str:
    """How long before delivery the reference zone closes, from its MarketSpec."""
    day = _R(ctx.results).m("backtest.b3.eur_per_mw_year").window.end
    rule = ctx.es.gate_closure_rule(day, Scope.INTRAZONAL)
    if rule.kind == GateClosureKind.PER_PRODUCT:
        return f"Each product closes {rule.offset_minutes} minutes before delivery"
    shortest = min(ctx.es.product_minutes(day))
    latest = rule.offset_minutes + 60 - shortest
    return (
        f"{ctx.es.name} closes in hourly rounds, {rule.offset_minutes} to {latest} minutes "
        "before delivery"
    )


def _rule_minutes(spec: MarketSpec, scope: Scope, day: dt.date) -> str:
    try:
        return f"{spec.gate_closure_rule(day, scope).offset_minutes} min"
    except LookupError:
        return "n/a"


# README ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ReadmeChart:
    name: str
    heading: str
    report: str


README_CHARTS = (
    ReadmeChart(
        "term_structure", "Liquidity and price variability before gate closure", "analytics.md"
    ),
    ReadmeChart(
        "backtest_waterfall", "What a battery earns, and what naive fills add", "backtest.md"
    ),
    ReadmeChart("flow_markouts", "Who gains after trading: markouts by archetype", "flow.md"),
)


def scorecard_rows(ctx: PageContext) -> list[tuple[str, str, str]]:
    """(label, metric key, format) of the README contract's headline scorecard (SPEC 5)."""
    h = ctx.flow.markouts.headline_horizon_minutes
    solar = ctx.flow.labels()[ctx.flow.solar_archetype]
    volume_unit = _R(ctx.results).m("market.volume_per_day").unit
    return [
        (f"Continuous volume per day ({volume_unit})", "market.volume_per_day", "mwh"),
        (
            "Share of volume in the last 60 min before gate closure",
            "market.share_volume_last_60min_before_gct",
            "share",
        ),
        ("Median abs(ID3_gct - DA), €/MWh", "analytics.indices.median_abs_id3_gct_minus_da", "eur"),
        ("BESS value, day-ahead only (B0), k€/MW/yr", "backtest.b0.eur_per_mw_year", "keur"),
        ("+ continuous, naive fills (B2), k€/MW/yr", "backtest.b2.eur_per_mw_year", "keur"),
        ("+ continuous, taker fills (B3), k€/MW/yr", "backtest.b3.eur_per_mw_year", "keur"),
        (
            "Perfect foresight, one price per quarter-hour, no costs (B5), k€/MW/yr",
            "backtest.b5.eur_per_mw_year",
            "keur",
        ),
        ("B3 / B5 (B5 is not a ceiling)", "backtest.capture_ratio_b3_over_b5", "share"),
        (
            "Backtest inflation B2 - B3, k€/MW/yr",
            "backtest.inflation_b2_minus_b3_eur_per_mw_year",
            "keur",
        ),
        (
            f"Markout of {solar.lower()} selling, at +{h} min, €/MWh",
            f"flow.{ctx.flow.solar_archetype}.sell_markout_h{h}_eur_mwh",
            "signed",
        ),
        *execution_rows(ctx),
        *esios_rows(ctx),
    ]


def execution_rows(ctx: PageContext) -> list[tuple[str, str, str]]:
    """B3 - B0 at the mark and at the fill window's VWAP, when that sensitivity ran."""
    r = _R(ctx.results)
    candidates = [
        ("Continuous uplift B3 - B0, fills priced from the mark, k€/MW/yr", UPLIFT, "keur"),
        (
            "Continuous uplift B3 - B0, fills priced from the fill window, k€/MW/yr",
            UPLIFT_WINDOW,
            "keur",
        ),
    ]
    return [row for row in candidates if _has(r, row[1])] if _has(r, UPLIFT_WINDOW) else []


def esios_rows(ctx: PageContext) -> list[tuple[str, str, str]]:
    """Rows beyond the SPEC's ten, present when the e·sios imbalance prices were used."""
    r = _R(ctx.results)
    candidates = [
        (
            "Staying short into imbalance vs closing at ID1_gct, €/MWh",
            OUTSIDE + "mean_short_cost_eur_mwh",
            "eur",
        ),
        (
            "Staying long into imbalance vs closing at ID1_gct, €/MWh",
            OUTSIDE + "mean_long_cost_eur_mwh",
            "eur",
        ),
        (
            "Leaving positions open at expected imbalance cost (B3_EXP - B3), k€/MW/yr",
            B3_EXP,
            "keur",
        ),
    ]
    return [row for row in candidates if _has(r, row[1])]


def _scorecard(ctx: PageContext) -> str:
    r = _R(ctx.results)
    rows = []
    for label, key, kind in scorecard_rows(ctx):
        value, ci = r.fmt(key, kind)
        m = r.m(key)
        rows.append([label, value, ci, f"{m.n:,} {m.n_counts}", r.window(key)])
    return table(["Metric", "Value", "95% CI", "N", "Window"], rows)


def _readme_chart(ctx: PageContext, chart: ReadmeChart) -> list[str]:
    r = _R(ctx.results)
    png, page = f"{chart.name}.png", f"{chart.name}.html"
    report = f"reports/{chart.report}"
    if png in ctx.figures:
        picture = f"![{chart.heading}](reports/figures/{png})"
        if page in ctx.figures:
            picture += f"\n\n[Interactive version](reports/figures/{page})"
    elif page in ctx.figures:
        picture = (
            f"*Interactive chart: [reports/figures/{page}](reports/figures/{page}). No static "
            "image yet: `make report IMAGES=1` renders it (needs a Chromium-based browser).*"
        )
    else:
        picture = f"*No chart in this run. See [{report}]({report}).*"
    if chart.name == "term_structure":
        late = ctx.analytics.term_structure.late_window_minutes
        early = ctx.analytics.term_structure.early_window_minutes
        share = r.fmt("market.share_volume_last_60min_before_gct", "share")[0]
        lk = f"analytics.term.mean_abs_5min_change_{late[0]}_{late[1]}min_before_gct"
        ek = f"analytics.term.mean_abs_5min_change_{early[0]}_{early[1]}min_before_gct"
        line = (
            f"{share} of volume trades in the last hour before gate closure, and 5-minute price "
            f"moves average {r.fmt(lk, 'eur')[0]} €/MWh in the last {late[1]} minutes against "
            f"{r.fmt(ek, 'eur')[0]} €/MWh {early[0] // 60}-{early[1] // 60} hours out. "
            "*Implication:* liquidity and price risk arrive together. Size and urgency of "
            "orders should depend on the time left to gate closure."
        )
    elif chart.name == "backtest_waterfall":
        line = (
            f"Continuous trading with taker fills adds {r.text(UPLIFT, 'keur', '€/MW/yr')} over "
            "day-ahead alone. Naive fills would add "
            f"{r.fmt('backtest.inflation_b2_minus_b3_eur_per_mw_year', 'keur')[0]} €/MW/yr more"
            + (
                ". With taker fills priced from the trades in the fill window, not from the "
                f"mark before the decision, the uplift is {r.fmt(UPLIFT_WINDOW, 'keur')[0]} "
                f"€/MW/yr (95% CI {r.fmt(UPLIFT_WINDOW, 'keur')[1]})"
                if _has(r, UPLIFT_WINDOW)
                else ""
            )
            + ". *Implication:* ask how fills were modelled, and at what price, before trusting "
            "any intraday battery business case."
        )
    else:
        h = ctx.flow.markouts.headline_horizon_minutes
        labels = ctx.flow.labels()
        solar = ctx.flow.solar_archetype
        line = (
            f"{labels[FOREIGN]}: {r.fmt(f'flow.{FOREIGN}.markout_h{h}_eur_mwh', 'signed')[0]} "
            f"€/MWh at +{h} min. {labels[solar]} selling: "
            f"{r.fmt(f'flow.{solar}.sell_markout_h{h}_eur_mwh', 'signed')[0]} €/MWh. "
            "*Implication:* it matters who is on the other side. Quote tighter to solar "
            "sellers and more carefully to cross-border flow."
        )
    return [
        f"### {chart.heading}",
        "",
        picture,
        "",
        line,
        "",
        f"Details: [{report}]({report}).",
        "",
    ]


MERMAID = """```mermaid
flowchart LR
  subgraph Inputs
    OMIE["OMIE public files"]
    ESIOS["REE e·sios API<br/>imbalance prices, forecasts<br/>(optional token)"]
    EPEX["EPEX trades file<br/>(synthetic fixture only)"]
    SPEC["config/markets/*.yaml<br/>MarketSpec"]
  end
  OMIE --> DL["Downloader<br/>rate-limited, cached, manifest"] --> PA["Parsers"]
  ESIOS --> DL
  PA --> AO["OmieTradesAdapter"]
  EPEX --> AE["EpexTradesAdapter"]
  SPEC --> AO
  SPEC --> AE
  AO --> ST[("Parquet store<br/>canonical trades, UTC")]
  AE -.-> ST
  ST --> QA["qa"]
  ST --> AN["analytics"]
  ST --> RP["replay<br/>no look-ahead"]
  ST --> FL["flow<br/>archetypes, markouts"]
  RP --> EX["execution<br/>fill models M0-M3"]
  EX --> SG["strategy<br/>HiGHS rolling intrinsic, B0-B5"]
  RP --> LG["ledger<br/>quarter-hour legs"]
  QA --> RJ["reports/results.json"]
  AN --> RJ
  SG --> RJ
  FL --> RJ
  RJ --> RE["report<br/>README, docs"]
```"""


def readme(ctx: PageContext) -> str:
    r = _R(ctx.results)
    a = ctx.asset
    infl = "backtest.inflation_b2_minus_b3_eur_per_mw_year"
    capture = "backtest.capture_ratio_b3_over_b5"
    window_b3 = "backtest.sensitivity.taker_price.window.b3_eur_per_mw_year"
    b3 = r.fmt("backtest.b3.eur_per_mw_year", "keur")[0]
    why = (
        f"With taker fills priced at the mark it earns {b3} €/MW/yr, {_versus(r, UPLIFT)} its "
        "day-ahead schedule alone."
    )
    if _has(r, window_b3) and _has(r, UPLIFT_WINDOW):
        why += (
            " With the same fills priced from the trades in the "
            f"{ctx.backtest.replay.step_minutes} minutes after each decision it earns "
            f"{r.fmt(window_b3, 'keur')[0]}, {_versus(r, UPLIFT_WINDOW)} the day-ahead schedule. "
            "Without order-book data neither price can be confirmed, and a real taker could "
            "do worse than both."
        )
    why += (
        " Naive fills (all at the window VWAP, no size limit) would report "
        f"{r.fmt('backtest.b2.eur_per_mw_year', 'keur')[0]}."
        if r.sign(infl) > 0
        else " Naive fills report no measurably different value."
    )
    b5_note = (
        "B5 knows every price in advance but trades each quarter-hour once, at its ID3_gct (the "
        "average price of the contract's last three hours of trading), with no costs. B3 can "
        "trade the same contract several times as its price moves, selling high and buying "
        "back low, which B5 cannot. So B5 is a reference, not a ceiling: "
        + (
            "B3 earns more than B5 (the whole interval of B3 / B5 lies above 100%)."
            if r.above(capture, 1.0)
            else "the interval of B3 / B5 includes 100%."
            if r.above(capture, 1.0) is None
            else "here B3 stays below it."
        )
        + (
            " That lead depends on the fill price. With taker fills priced from the trades "
            f"after each decision instead of the mark, B3 earns {r.fmt(window_b3, 'keur')[0]} "
            "€/MW/yr"
            + (", below B5." if r.v(window_b3) < r.v("backtest.b5.eur_per_mw_year") else ".")
            if _has(r, window_b3)
            else ""
        )
    )
    lines = [
        "# Gate Closure Lab",
        "",
        f"[![CI]({REPO_URL}/actions/workflows/ci.yml/badge.svg)]({REPO_URL}/actions/workflows/ci.yml)",
        "",
        f"Gate Closure Lab replays every trade of the Iberian continuous intraday market (OMIE, "
        f"SIDC) to measure what a {a.power_mw:g} MW / {a.energy_mwh:g} MWh battery earns there "
        f"once its orders pay costs and take only volume that actually traded. {why}",
        "",
        "The idea behind it: continuous intraday is less a forecasting problem than a sequential "
        f"decision problem ([Boukas et al., 2021]({BOUKAS_2021_DOI})) with limited liquidity, a "
        "hard deadline (gate closure) and an outside option (imbalance settlement). The edge "
        "comes from information, flexibility and execution. The engine is market-agnostic: "
        "German EPEX trades map onto the same schema through an adapter.",
        "",
        "## Headline scorecard",
        "",
        "Generated by `gateclosure report` from [reports/results.json](reports/results.json). "
        f"Intervals: 95% block bootstrap over runs of {ctx.boot.block_days} consecutive delivery "
        f"days ({ctx.boot.n_resamples:,} resamples). "
        "Windows differ by row: statistics that need the 15-minute day-ahead price, and the "
        "backtest, start when that auction began.",
        "",
        _scorecard(ctx),
        "",
        b5_note,
        "",
        "## Three charts",
        "",
    ]
    for chart in README_CHARTS:
        lines += _readme_chart(ctx, chart)
    lines += [
        "## Reproduce in three commands",
        "",
        f"After `git clone {REPO_URL}` and `make setup` (uv and pre-commit):",
        "",
        "```",
        "make data     # download OMIE's public files (rate-limited, cached), build the store, QA",
        "make all      # analytics, backtest (all benchmarks, sensitivities), flow, report",
        "make report   # README, docs and charts from reports/results.json",
        "```",
        "",
        "`make check` runs ruff, `mypy --strict src` and the offline test suite.",
        "",
        "## Architecture",
        "",
        MERMAID,
        "",
        "## Backtest assumptions",
        "",
        "Rendered from `config/assets/` and `config/backtest/`. Edit the configuration, not "
        "this table.",
        "",
        backtest_report.README_BEGIN,
        backtest_report.assumptions_table(ctx.asset, ctx.backtest).strip(),
        backtest_report.README_END,
        "",
        "## Documents",
        "",
        f"- [Desk memo](docs/desk_memo.md): {_memo_findings(r)} findings, each with its "
        "trading implication, "
        "size and caveat.",
        "- [Methodology](docs/methodology.md): data, indices, statistics, backtest and flow.",
        "- [Limitations](docs/limitations.md): what the data and models cannot show.",
        "- [Porting to Germany](docs/porting_to_germany.md): the DE-LU market spec, the EPEX "
        "adapter and the quarter-hour ledger.",
        "- Reports: [QA](reports/qa.md), [analytics](reports/analytics.md), "
        "[backtest](reports/backtest.md), [participant flow](reports/flow.md).",
        "- [Specification](docs/SPEC.md).",
        "",
        "## Commands",
        "",
        table(
            ["Command", "What it does"],
            [
                ["`make setup`", "`uv sync` and `pre-commit install`"],
                ["`make check`", "ruff, `mypy --strict src`, pytest (offline)"],
                ["`make data`", "download, build the Parquet store, write the QA report"],
                ["`make analytics`", "microstructure analytics"],
                [
                    "`make backtest`",
                    "replay and BESS benchmarks (`BENCH=all`, `SENS=1` for sensitivities)",
                ],
                ["`make flow`", "participant archetypes, markouts and liquidity provision"],
                [
                    "`make report`",
                    "README and docs from `results.json` (`IMAGES=1` also renders the charts "
                    "as PNG)",
                ],
                ["`make all`", "data, analytics, backtest, flow, report"],
            ],
        ),
        "",
        f"Optional input: `{ESIOS_TOKEN}`, a personal token for REE's e·sios API, set in the "
        "environment or in a gitignored `.env` file and never committed. With it, `make data` "
        "also fetches Spanish imbalance prices, which settle the backtest's residual "
        "imbalance, and REE's demand, wind and solar forecasts, which feed the "
        "forecast-revision analysis. Without it both fall back as described in "
        "[docs/limitations.md](docs/limitations.md).",
        "",
        "Requirements: [uv](https://docs.astral.sh/uv/) (it installs Python 3.12) and GNU make "
        "(on Windows: `winget install ezwinports.make`). Static charts need a Chromium-based "
        "browser: Chrome is found by default. For another, set `BROWSER_PATH` to its "
        "executable.",
        "",
        "## Rules",
        "",
        "- No look-ahead: a decision at time t sees only trades with `trade_ts_utc < t`. A "
        "truncation-invariance test enforces it.",
        "- UTC everywhere internally. Local time only at parsing and in plot labels.",
        "- Units in column names. Price changes in €/MWh, never log returns.",
        "- Every published number comes from `reports/results.json`, with its N, its window "
        "and a confidence interval from a block bootstrap over delivery days.",
        "- Public outputs are aggregated by archetype. No firm names, agent codes or unit codes.",
        "- Network access only through the downloader (at most one request per second, "
        "cached, with a manifest). Tests and CI never touch the network.",
        "",
        "## References",
        "",
        "- Boukas, I., Ernst, D., Théate, T., Bolland, A., Huynen, A., Buchwald, M., Wynants, C. "
        "and Cornélusse, B. (2021). A deep reinforcement learning framework for continuous "
        "intraday market bidding. *Machine Learning*, 110(9), 2335-2387. "
        f"[doi:10.1007/s10994-021-06020-8]({BOUKAS_2021_DOI}). Preprint: "
        "[arXiv:2004.05940](https://arxiv.org/abs/2004.05940).",
        "",
        "## Data and terms of use",
        "",
        "Code: [MIT](LICENSE).",
        "",
        "Data: source OMIE (www.omie.es). OMIE's [legal notice](https://www.omie.es/en/legal-"
        "warning) allows free use of the public information on its website provided its "
        "original content is fully respected, requires citing the source when the information "
        "is used in its original format, and disclaims liability for any use, manipulation or "
        "alteration. It grants no redistribution licence. This repository therefore never "
        "commits or redistributes raw OMIE files (they stay under the gitignored `data/`) and "
        "publishes only aggregated statistics derived from them, citing OMIE as the source "
        "([reports/qa.md](reports/qa.md), section 13). REE's e·sios series are fetched with "
        "a personal token, kept under `data/` like OMIE's files, and appear here only as "
        "derived statistics. EPEX SPOT trade files are sold by subscription. None is in this "
        "repository.",
    ]
    return "\n".join(lines).rstrip() + "\n"


# Desk memo -------------------------------------------------------------------------------------


def _finding(title: str, finding: str, implication: str, size: str, caveat: str) -> list[str]:
    return [
        f"### {title}",
        "",
        f"- **Finding.** {finding}",
        f"- **Trading implication.** {implication}",
        f"- **Size.** {size}",
        f"- **Caveat.** {caveat}",
        "",
    ]


def desk_memo(ctx: PageContext) -> str:
    r = _R(ctx.results)
    labels = ctx.flow.labels()
    h = ctx.flow.markouts.headline_horizon_minutes
    solar = ctx.flow.solar_archetype
    fills = ctx.backtest.fills
    lines = [
        f"# Desk memo: {_memo_findings(r)} findings",
        "",
        "For heads of intraday desks and battery optimisers. Each finding gives the trading "
        "implication, its size with a 95% block bootstrap interval, N and window, and the "
        "caveat that matters most. Generated from `reports/results.json`. Details in the "
        "reports linked from the [README](../README.md).",
        "",
    ]

    infl, share = (
        "backtest.inflation_b2_minus_b3_eur_per_mw_year",
        "backtest.inflation_b2_over_b3_share",
    )
    if r.sign(infl) > 0:
        lines += _finding(
            "1. Naive fills inflate a battery's intraday value",
            "Filling every order at the window VWAP, with no size limit, reports far more value "
            "than paying the spread and impact on a participation-capped share of traded volume.",
            "Any continuous-intraday business case for a battery should state its fill model. "
            "Without one, discount the intraday uplift heavily.",
            f"B2 - B3 = {r.text(infl, 'keur', '€/MW/yr')}. Naive fills report "
            f"{r.fmt(share, 'share')[0]} more than taker fills.",
            "Every fill model is an assumption about orders the data does not show: OMIE "
            "publishes trades, not the order book.",
        )
    else:
        lines += _finding(
            "1. Fill models do not move a battery's intraday value",
            "Naive and taker fills give no measurably different value.",
            "The fill model is not the binding assumption here.",
            f"B2 - B3 = {r.text(infl, 'keur', '€/MW/yr')}.",
            "OMIE publishes trades, not the order book.",
        )

    up = UPLIFT
    rests_on_price = _has(r, UPLIFT_WINDOW) and r.sign(up) > 0 and r.sign(UPLIFT_WINDOW) <= 0
    mostly_price = _has(r, UPLIFT_WINDOW) and r.sign(up) > 0 and r.v(UPLIFT_WINDOW) < 0.5 * r.v(up)
    lines += _finding(
        "2. "
        + (
            "The continuous uplift depends on the price a taker fill is given"
            if rests_on_price
            else "The continuous market pays, but most of the uplift depends on the fill price"
            if mostly_price
            else "The continuous market still pays after costs and fill limits"
            if r.sign(up) > 0
            else "After costs and fill limits the continuous market adds nothing measurable"
        ),
        "Re-optimising every "
        f"{ctx.backtest.replay.step_minutes} minutes on top of the day-ahead schedule, "
        f"paying the half-spread, impact and fees and taking at most "
        f"{100 * fills.participation_cap:g}% of traded volume per step, "
        + (
            "earns more than the day-ahead schedule alone."
            if r.sign(up) > 0
            else "earns no measurable premium over the day-ahead schedule alone."
        ),
        (
            "Do not book this uplift on a taker model priced at the mark. Priced from the trades "
            "the order would actually meet, in the window after the decision, it is not "
            "measurably above zero. Test the execution price, ideally against order-book data, "
            "before counting on it."
            if rests_on_price
            else "Keep a battery's day-ahead schedule open to the continuous market, but do not "
            "book the uplift on one fill model. Priced from the trades in the window after the "
            "decision, it is less than half as large, and without order-book data neither price "
            "bounds what a real taker would get. Most of the modelled value needs fills close "
            "to the price the decision saw."
            if mostly_price
            else "Keep a battery's day-ahead schedule open to the continuous market. The value "
            "is in re-optimising against price moves as they happen, not in forecasting the "
            "late price."
        ),
        f"B3 - B0 = {r.text(up, 'keur', '€/MW/yr')}."
        + (
            f" Fills priced from the last trade before the decision: "
            f"{r.fmt(UPLIFT_LAST, 'keur')[0]} €/MW/yr (95% CI {r.fmt(UPLIFT_LAST, 'keur')[1]})."
            if _has(r, UPLIFT_LAST)
            else ""
        )
        + (
            f" From the fill window's VWAP: {r.fmt(UPLIFT_WINDOW, 'keur')[0]} €/MW/yr (95% CI "
            f"{r.fmt(UPLIFT_WINDOW, 'keur')[1]})."
            if _has(r, UPLIFT_WINDOW)
            else ""
        )
        + (
            f" At {_spread_scale(ctx):g} times the estimated half-spread: "
            f"{r.text(doubled, 'keur', '€/MW/yr')}."
            if (doubled := _doubled_spread(ctx))
            else ""
        ),
        (
            "With no order book the half-spread is an estimate, and the value rests on fills "
            f"that end {r.fmt(FILL_VS_LATE, 'eur')[0]} €/MWh better than ID1_gct after costs. "
            "Trade data cannot split that into price reversion and bid-ask bounce. "
            if _fills_beat_late(r)
            else ""
        )
        + "Residual imbalance is settled "
        + _imbalance_settlement(r, ctx.backtest.settlement.imbalance_premium_eur_mwh)
        + ".",
    )

    late = ctx.analytics.term_structure.late_window_minutes
    early = ctx.analytics.term_structure.early_window_minutes
    lk = f"analytics.term.mean_abs_5min_change_{late[0]}_{late[1]}min_before_gct"
    ek = f"analytics.term.mean_abs_5min_change_{early[0]}_{early[1]}min_before_gct"
    lines += _finding(
        "3. Liquidity and price risk peak in the last hour before gate closure",
        "Volume crowds into the last hour before gate closure, and 5-minute price moves are "
        "largest there.",
        "Plan to trade late for size but price the risk: moves grow as volume arrives, so "
        "urgency should be a function of minutes to gate closure.",
        f"Share of volume in the last 60 min: "
        f"{r.text('market.share_volume_last_60min_before_gct', 'share')}. Mean |5-min VWAP "
        f"change|, last {late[1]} min: {r.fmt(lk, 'eur')[0]} €/MWh (95% CI "
        f"{r.fmt(lk, 'eur')[1]}). {early[0]}-{early[1]} min out: {r.fmt(ek, 'eur')[0]} €/MWh "
        f"(95% CI {r.fmt(ek, 'eur')[1]}).",
        f"{_iberian_lead(ctx)}. Measure time to gate closure, not to delivery.",
    )

    taus = ctx.analytics.efficiency.taus_minutes
    r2 = {t: f"analytics.efficiency.oos_r2_tau_{t}min" for t in taus}
    best = max(taus, key=lambda t: r.v(r2[t]))
    lines += _finding(
        "4. The price path alone barely forecasts the late price"
        if r.above(r2[best], 0.0) is not True or r.v(r2[best]) < WEAK_R2
        else "4. The price path predicts part of the late price",
        "Walk-forward by month, recent VWAP and drift explain "
        + ("almost none" if r.v(r2[best]) < WEAK_R2 else "some")
        + " of the variance of the move to ID3_gct at any decision time.",
        (
            "Do not expect a price-path model to forecast the late price, but do not read a "
            "small R² as no value either: a weak signal traded often and cheaply pays. B3's "
            "re-optimising fills end "
            f"{r.fmt(FILL_VS_LATE, 'eur')[0]} €/MWh better than ID1_gct after costs. Judge "
            "such a model by its P&L after costs, not by R²."
        )
        if _fills_beat_late(r)
        else "The intraday edge is information (forecast updates, flows) and flexibility "
        "more than charting the price.",
        f"Best out-of-sample R², at {best} min before gate closure: {r.text(r2[best], 'plain')}.",
        (
            "A linear model on price features only. REE's forecast revisions (demand, wind, "
            "solar, H+3 - D+1) explain only a small part of ID3_gct - DA: out-of-sample R² "
            f"{r.text(FUNDAMENTALS, 'share')}, and the H+3 forecast is made inside the ID3 "
            "window, so it explains the late price rather than predicting it "
            "(analytics report, section G)."
        )
        if _has(r, FUNDAMENTALS)
        else "A linear model on price features only. Fundamentals (e·sios forecast "
        "revisions) need a token this run did not have.",
    )

    fk = f"flow.{FOREIGN}.markout_h{h}_eur_mwh"
    sk = f"flow.{solar}.sell_markout_h{h}_eur_mwh"
    lines += _finding(
        "5. Cross-border flow is informed. Solar selling is not",
        f"{h} minutes after a trade, the price has moved toward "
        + ("cross-border counterparties" if r.sign(fk) > 0 else "neither side consistently")
        + " and "
        + (
            "against solar units that sold"
            if r.sign(sk) < 0
            else "not measurably against solar sellers"
        )
        + ".",
        "Quote tighter to solar flow and wider, or skewed, to cross-border flow near gate closure.",
        f"{labels[FOREIGN]}: {r.text(fk, 'signed', '€/MWh')}. {labels[solar]} selling: "
        f"{r.text(sk, 'signed', '€/MWh')}.",
        "Markouts are gross of costs and defined only where the contract trades near t + h. "
        "They say who gained, not why.",
    )
    if _has(r, OUTSIDE + "mean_short_cost_eur_mwh"):
        lines += _outside_finding(r)
    return "\n".join(lines).rstrip() + "\n"


def _doubled_spread(ctx: "PageContext") -> str | None:
    """Metric key of B3 - B0 at the largest half-spread scale, if that sensitivity ran."""
    key = backtest_report.doubled_spread_key(ctx.backtest)
    return f"backtest.{key}" if key and _has(_R(ctx.results), f"backtest.{key}") else None


def _spread_scale(ctx: "PageContext") -> float:
    return max(ctx.backtest.sensitivities.half_spread_scale, default=1.0)


def _fills_beat_late(r: _R) -> bool:
    return _has(r, FILL_VS_LATE) and r.sign(FILL_VS_LATE) > 0


def _drift_dominates(r: _R) -> bool:
    premium = "backtest.b3_exp_minus_b3.imbalance_premium_eur_per_mw_year"
    trading = "backtest.b3_exp_minus_b3.trading_at_late_eur_per_mw_year"
    return (
        _has(r, premium)
        and _has(r, trading)
        and r.sign(trading) < 0
        and abs(r.m(trading).value) > abs(r.m(premium).value)
    )


def _outside_finding(r: _R) -> list[str]:
    short, long_ = OUTSIDE + "mean_short_cost_eur_mwh", OUTSIDE + "mean_long_cost_eur_mwh"
    cheaper, better = OUTSIDE + "share_short_cheaper", OUTSIDE + "share_long_better"
    costly = r.sign(short) > 0 and r.sign(long_) > 0
    cost = "backtest.b3.execution_cost_eur_per_mwh"
    return _finding(
        "6. Missing gate closure is expensive on average, but not always"
        if costly
        else "6. The imbalance price is not worse than the late price in both directions",
        "Against closing in the last hour before gate closure (ID1_gct), a position left open "
        "into imbalance settlement paid "
        + ("more whether it was short or long" if costly else "more in one direction only")
        + f". Staying open was still the cheaper choice in {r.fmt(cheaper, 'share')[0]} "
        f"(short) and {r.fmt(better, 'share')[0]} (long) of quarter-hours.",
        "Treat imbalance settlement as a costly outside option, not a free fallback: the "
        "deadline is hard, and the risk of being caught open sits in the tail "
        f"(95th percentile {r.fmt(OUTSIDE + 'p95_short_cost_eur_mwh', 'eur')[0]} €/MWh short, "
        f"{r.fmt(OUTSIDE + 'p95_long_cost_eur_mwh', 'eur')[0]} €/MWh long)"
        + (
            ". A battery that leaves positions open whenever their expected imbalance cost "
            "looks smaller than closing them earns "
            + ("less" if r.sign(B3_EXP) < 0 else "more" if r.sign(B3_EXP) > 0 else "no more")
            + " than one that closes them (B3_EXP - B3 below)"
            + (
                ", mostly through price moves before gate closure rather than the imbalance "
                "price itself."
                if _drift_dominates(r)
                else "."
            )
            if _has(r, B3_EXP)
            else "."
        ),
        f"Staying short: {r.text(short, 'eur', '€/MWh')}. Staying long: "
        f"{r.text(long_, 'eur', '€/MWh')}."
        + (f" B3_EXP - B3 = {r.text(B3_EXP, 'keur', '€/MW/yr')}." if _has(r, B3_EXP) else ""),
        "Ex post: the imbalance price is not known at gate closure. Closing late also pays the "
        "half-spread and fees"
        + (f" (B3 paid {r.fmt(cost, 'eur')[0]} €/MWh)" if _has(r, cost) else "")
        + ". Recent months' imbalance prices are still provisional.",
    )


# Methodology -----------------------------------------------------------------------------------


def methodology(ctx: PageContext) -> str:
    bt, a, fl = ctx.backtest, ctx.analytics, ctx.flow
    r = _R(ctx.results)
    idx = a.indices
    lines = [
        "# Methodology",
        "",
        "How every number in this repository is produced. Parameters are read from "
        "`config/`. Results are in `reports/results.json` and the reports.",
        "",
        "## Data",
        "",
        "- **Source:** OMIE's public trade files (every continuous trade with contract, both "
        "sides' agent, unit and zone, price, quantity and match time), day-ahead and IDA "
        "prices, and OMIE's per-period continuous statistics, fetched by one "
        "downloader (rate-limited, cached, with a SHA-256 manifest).",
        "- **REE e·sios (optional):** peninsular imbalance prices per 15-minute settlement "
        "period and REE's hourly demand, wind and solar forecasts at two horizons (D+1, H+3), "
        "fetched by the same downloader with a personal token (QA report, section 18).",
        "- **Canonical schema:** each trade gets UTC delivery times, its gate closure from "
        "`config/markets/*.yaml`, minutes to gate closure, and flags for cross-border, ES-PT and "
        "same-agent trades ([SPEC](SPEC.md), section 3.1). Units are in column names.",
        "- **Time:** OMIE prints local times without a fold marker. In the repeated autumn hour "
        "a timestamp is resolved by feasibility (contract opening ≤ t ≤ gate closure). If both "
        "folds are feasible the trade is flagged ambiguous and left out of time-sensitive "
        "statistics. Counts are in [reports/qa.md](../reports/qa.md).",
        "- **Unit of `Cantidad`:** MW, confirmed against OMIE's published continuous totals "
        "(QA report, section 11).",
        "- **Validation anchor:** golden tests rebuild OMIE's published per-period VWAP, "
        "maximum and minimum from the trades. They need OMIE's raw files, which are never "
        "committed, so they run after `make data` and are skipped on a fresh clone and in CI.",
        "",
        "## Indices",
        "",
        f"- **ID3_gct / ID1_gct:** VWAP of a contract's trades in the last {idx.id3_minutes} / "
        f"{idx.id1_minutes} minutes before its gate closure.",
        "- **ID3_del / ID1_del:** the delivery-relative windows EPEX uses. In Iberia, gate "
        "closure comes before the last hour before delivery, so ID1_del is undefined.",
        "",
        "## Statistics",
        "",
        f"- **Intervals:** {100 * ctx.boot.level:g}% percentile intervals from "
        f"{resampling_text(ctx.boot.block_days)} ({ctx.boot.n_resamples:,} resamples, "
        f"seed {ctx.boot.seed}). Trades within a day are dependent, and results carry over "
        "from one day to the next.",
        "- **N and window** accompany every statistic in `results.json`.",
        f"- **Fitted models** are evaluated walk-forward by month (expanding window, first test "
        f"month after {a.efficiency.min_train_months} months). In-sample fits are never "
        "reported as performance.",
        "- **Price changes** are in €/MWh. Prices can be negative, so no log returns.",
        "",
        "## Microstructure analytics",
        "",
        "The analytics report ([reports/analytics.md](../reports/analytics.md)) covers:",
        "",
        "- volume and price variability against minutes to gate closure",
        "- indices measured from gate closure (ID3_gct, ID1_gct)",
        "- efficiency: does the price path predict ID3_gct?",
        "- the continuous market around the IDA halts",
        "- cross-border coupling",
        "- concentration of agent volume (HHI, published only as aggregates)",
        "- with e·sios data, how much REE's forecast revisions (H+3 - D+1, residual load = "
        "demand - wind - solar) explain of ID3_gct - DA, scored walk-forward like the "
        "efficiency model",
        "- with e·sios data, the outside option per quarter-hour: short imbalance price - "
        "ID1_gct (what staying short cost against buying late) and ID1_gct - long imbalance "
        "price (what staying long cost against selling late)",
        "",
        "## Backtest",
        "",
        f"- **Asset:** {ctx.asset.power_mw:g} MW / {ctx.asset.energy_mwh:g} MWh, round-trip "
        f"efficiency {100 * ctx.asset.round_trip_efficiency:g}%. Each day starts at "
        f"{100 * ctx.asset.initial_soc_share:g}% state of charge, so days are independent.",
        "- **Physical dispatch:** in delivery order. Once a quarter-hour's gate closes its "
        "position is final, and the battery follows it as closely as its power, state of charge "
        "and cycle budget allow. Within a quarter-hour it may charge and discharge, but never "
        "more than its rated power in total. That quarter-hour is then fixed, so every later "
        "decision starts from what the battery actually did, and a test checks that its state "
        "at t does not change when every trade after t is deleted. Plans aim to end the day at "
        f"{100 * ctx.asset.terminal_soc_share:g}% (a soft target with a "
        f"{bt.strategy.terminal_soc_penalty_eur_mwh:,.0f} €/MWh penalty in the LP). What the "
        "battery still holds above or below that at the end of the day is valued at the day's "
        "mean day-ahead price, net of the efficiency loss (and of degradation for a surplus).",
        f"- **Replay:** a decision every {bt.replay.step_minutes} minutes from the "
        "contracts' opening to the last gate closure. A decision at t sees only trades before "
        "t. A truncation-invariance test (deleting every trade after t changes nothing before "
        "t) enforces it.",
        f"- **Mark:** VWAP of the last {bt.mark.vwap_window_minutes} minutes, else the last "
        f"trade. Contracts whose last trade is older than {bt.mark.max_mark_age_minutes} "
        "minutes are not traded.",
        f"- **Costs:** half-spread from the Roll estimator over {bt.costs.roll_window_minutes} "
        "minutes, with a fallback by minutes-to-gate-closure bucket from the "
        f"{bt.costs.fallback_lookback_days} delivery days ending {bt.costs.fallback_lag_days} "
        "days before the traded day (the day before is still trading). Impact "
        "κσ√(q/V). OMIE's fixed operator fee per MW of available power (it charges no fee per "
        "MWh, QA report, section 14).",
        "- **Fill models:** M0 naive (all at the window VWAP, no size limit). M1 taker (mark ± "
        f"half-spread + impact, at most {100 * bt.fills.participation_cap:g}% of window "
        "volume). M2 passive (a limit at mark ∓ half-spread fills only against trades printing "
        f"through it). M3 hybrid (M2 until {bt.fills.hybrid_switch_minutes} minutes before gate "
        "closure, then M1). Sensitivity: M1 priced from the last trade before t, or from the "
        "VWAP of the fill window itself, instead of the mark. The fill window of a decision at "
        f"t is [t, t + {bt.replay.step_minutes} min), cut at gate closure. The SPEC writes "
        "(t, t + Δ]. With that form a trade stamped exactly at the next decision time would "
        "fill an order of the earlier decision, so what happened before that time would "
        "depend on a trade not yet printed. The truncation test covers this tie.",
        "- **Decision rule:** a HiGHS LP re-optimises the schedule over all open contracts "
        "(rolling intrinsic) and sends orders only if the plan beats holding by more than "
        f"{bt.strategy.hysteresis_eur:g} € after estimated costs.",
        "- **Benchmarks:** B0 day-ahead only (ex post, price taker). B1 adds the IDAs at "
        "their realised prices. B2, B3 and B4 add the continuous market under M0, M1, and "
        "M2/M3. B5 perfect foresight with one price per quarter-hour (the realised ID3_gct) "
        "and no costs. It is a reference, not a ceiling, because re-trading a contract as its "
        "price moves can earn more.",
        *(
            [
                "- **B3_EXP (sensitivity):** B3 whose decisions price a position left open at "
                "the mark ± its expected imbalance premium (by local delivery hour, from "
                "earlier days only) instead of the penalty. Dispatch and settlement as B3 "
                "([reports/backtest.md](../reports/backtest.md)).",
            ]
            if _has(r, B3_EXP)
            else []
        ),
        "- **Settlement:** residual imbalance "
        + _imbalance_settlement(r, bt.settlement.imbalance_premium_eur_mwh)
        + ". A long position receives the up price, a short one pays the down price "
        "(P.O. 14.4, QA report, section 18).",
        "- **Accounting:** cash recomputed from the fills must equal the running total, and "
        "the physical schedule must equal the net position plus imbalance, every day.",
        "",
        "## Participant flow",
        "",
        "- **Archetypes** from OMIE's register of offering units (technology of each unit), "
        "mapped in `config/flow.yaml`. The blank side of a cross-border trade is its own group.",
        f"- **Markouts:** side x (VWAP of the contract in t + h ± "
        f"{fl.markouts.half_window_minutes:g} min - price) for h in "
        f"{', '.join(str(x) for x in fl.markouts.horizons_minutes)} minutes, a window that "
        "starts after the trade. Volume-weighted, by archetype and minutes-to-gate-closure "
        "bucket. Where t + h is after gate closure the SPEC compares with ID1_gct instead. "
        "That average can include the trade itself, so it is reported apart, never pooled.",
        f"- **Disclosure rule:** a group or cell is published only with at least "
        f"{fl.disclosure.min_agents} agents and no agent above "
        f"{100 * fl.disclosure.max_top_agent_share:g}% of its volume. Where published totals "
        "would let a reader solve for an empty cell (every hour's net positions sum to zero, "
        "for example), further cells are left empty until none can be.",
        "",
        "## Portability",
        "",
        "Market rules live in `config/markets/*.yaml` (gate closure by scope and date, products, "
        "halts, imbalance). The German spec, the EPEX adapter and the quarter-hour position "
        "ledger are described in [porting_to_germany.md](porting_to_germany.md).",
    ]
    return "\n".join(lines).rstrip() + "\n"


# Limitations -----------------------------------------------------------------------------------


def limitations(ctx: PageContext) -> str:
    r = _R(ctx.results)
    h = ctx.flow.markouts.headline_horizon_minutes
    solar = ctx.flow.solar_archetype
    end = r.m("market.volume_per_day").window.end
    premium = ctx.backtest.settlement.imbalance_premium_eur_mwh
    provisional = (
        " REE revises its imbalance prices at each settlement. Recent months are provisional "
        "and are fetched again until they settle (`config/sources/esios.yaml`)."
        if _has(r, PROXY_SHARE[0])
        else ""
    )
    lines = [
        "# Limitations",
        "",
        "What the data and the models cannot tell you.",
        "",
        "1. **No order book.** OMIE publishes trades, not orders. Spreads are estimated from "
        "trade-to-trade price changes, and every fill model (M0-M3) is an assumption about how "
        "an order would have filled against the recorded trades. Nothing here can say who was "
        "the aggressor. Taker fills filled "
        f"{r.fmt('backtest.b3.fill_rate', 'share')[0]} of ordered energy (95% CI "
        f"{r.fmt('backtest.b3.fill_rate', 'share')[1]})."
        + (
            f" B3's fills end {r.fmt(FILL_VS_LATE, 'eur')[0]} €/MWh better than ID1_gct after "
            "costs (95% CI "
            f"{r.fmt(FILL_VS_LATE, 'eur')[1]}). Without the book that cannot be split into "
            "price reversion and bid-ask bounce, so the half-spread is stressed"
            + (
                f": at {_spread_scale(ctx):g} times the estimate, B3 - B0 is "
                f"{r.fmt(doubled2, 'keur')[0]} €/MW/yr."
                if (doubled2 := _doubled_spread(ctx))
                else "."
            )
            if _fills_beat_late(r)
            else ""
        ),
        "2. **Ex-post auction legs.** B0 and B1 trade the day-ahead and intraday auctions as "
        "price takers at the realised clearing prices. No bid could do exactly that.",
        "3. **The unit of `Cantidad`.** Settled as MW: OMIE's published totals match the summed "
        f"quantities with a pooled ratio of {r.fmt('qa.cantidad_unit_pooled_ratio', 'ratio')[0]} "
        f"over {r.m('qa.cantidad_unit_pooled_ratio').n:,} "
        f"{r.m('qa.cantidad_unit_pooled_ratio').n_counts}. Single quarter-hours differ by a few "
        "tenths of a MW for undocumented reasons.",
        "4. **The cross-border interpretation.** OMIE's file names no counterparty outside "
        "MIBEL: such a side has agent, unit and zone all blank. Rebuilt that way, the store "
        "matches OMIE's published export, import and internal volumes to within "
        f"{r.fmt('qa.cross_border_published_max_abs_diff_gwh', 'eur')[0]} GWh "
        f"({_count(r.m('qa.cross_border_published_max_abs_diff_gwh'))} checked, QA report, "
        "section 17). Which foreign zone the counterparty is in stays unknown, and flows are not "
        "checked against ENTSO-E data. Cross-border trades carry "
        f"{r.fmt('market.cross_border_share_volume', 'share')[0]} of volume.",
        "5. **Publication lag.** OMIE publishes trade files with a lag (SPEC, section 0). The "
        f"newest complete delivery day in this run is {end}. Nothing here is live.",
        "6. **Fill-model and cost assumptions.** Participation cap, impact coefficient, "
        "hysteresis and the hybrid switch are parameters, not estimates (`config/backtest/`). "
        "OMIE's fee is the regulated one, fixed per MW (QA report, section 14). A "
        "representative's or clearing fee per MWh is only a sensitivity, and the system "
        "operator's charges are left out. A taker fill is priced from the mark, a VWAP of the "
        "minutes before the decision, while its volume comes from the minutes after it"
        + (
            f". Priced from that window instead, B3 - B0 is {r.fmt(UPLIFT_WINDOW, 'keur')[0]} "
            f"€/MW/yr against {r.fmt(UPLIFT, 'keur')[0]} (backtest report, Execution price). "
            "These are two scenarios, not bounds on what a real taker would get"
            if _has(r, UPLIFT_WINDOW)
            else ""
        )
        + ". Residual imbalance is settled "
        + _imbalance_settlement(r, premium)
        + "."
        + provisional
        + (
            " B3_EXP, which leaves a position open on purpose when that looks cheaper than "
            "closing it, is a sensitivity: whether a balance responsible party may do so is "
            "not assessed here."
            if _has(r, B3_EXP)
            else ""
        ),
        "7. **B5 is not a ceiling.** B5 knows every price in advance but trades each "
        "quarter-hour once, at its ID3_gct. Re-trading a contract as its price moves can earn "
        f"more, and B3 earns {r.fmt('backtest.capture_ratio_b3_over_b5', 'share')[0]} of B5 "
        f"(95% CI {r.fmt('backtest.capture_ratio_b3_over_b5', 'share')[1]}). How much of that "
        "lead is real depends on the fill price (item 6).",
        f"8. **Markouts are defined only where the contract trades near t + h.** At +{h} min, "
        f"{r.fmt(f'flow.{solar}.markout_defined_share_h{h}', 'share')[0]} of solar volume has "
        "a reference price. The rest is not known to behave the same.",
        "9. **The unit register is a snapshot.** OMIE lists today's units. Units retired "
        "earlier count as unregistered. A unit's technology does not say how its owner trades.",
        "10. **OMIE data terms.** Free use with the source cited and the content respected. "
        "No redistribution licence. Only aggregated, derived statistics are published "
        "(QA report, section 13).",
        (
            "11. **Forecasts without vintages.** REE keeps one value per hour and forecast "
            "horizon, not the versions in between, so a revision is H+3 - D+1. H+3 is made "
            "three hours before the hour, inside the ID3 window: the revision explains the "
            "late price and is not a signal a desk had when the window opened. Peninsular "
            "Spain only. Portugal's forecasts are not used."
        )
        if _has(r, FUNDAMENTALS)
        else f"11. **e·sios not used.** `{ESIOS_TOKEN}` was not set: residual imbalance is "
        "settled at a proxy and the forecast-revision analysis is not built.",
        "12. **Germany is not tested on real data.** The EPEX adapter runs on a synthetic "
        "fixture. EPEX trade files are sold by subscription "
        "([porting_to_germany.md](porting_to_germany.md)).",
        "13. **Static charts need a browser.** PNG export runs a Chromium-based browser "
        "(Chrome, or the one `BROWSER_PATH` names). Without one, the HTML pages still carry "
        "every chart.",
    ]
    return "\n".join(lines).rstrip() + "\n"


# Porting to Germany ----------------------------------------------------------------------------

EPEX_MAPPING = (
    ("TradeId", "trade_id", "`EPEX:<TradeId>`, the two legs of a trade share it"),
    ("Side", "buy_area / sell_area", "BUY and SELL legs are paired into one trade"),
    ("Product", "contract_label_raw", "Hour, Half Hour, Quarter Hour, XBID, Intraday"),
    ("DeliveryStart, DeliveryEnd", "delivery_start_utc, delivery_end_utc", "UTC in the file"),
    ("ExecutionTime", "trade_ts_utc", "UTC with milliseconds, never ambiguous"),
    ("DeliveryArea", "buy_area, sell_area", "control area DE1-DE4, sets the scope"),
    ("TradePhase", "(check)", "CONT, SDAT (same control area) or AUCT"),
    ("UserDefinedBlock", "product length", "a block may span several products"),
    ("SelfTrade", "is_self_trade", "null if it cannot be determined"),
    ("Price, Currency", "price_eur_mwh", "EUR only"),
    ("Volume, VolumeUnit", "energy_mwh, qty_mw", "MWh, MW = MWh / product hours"),
    ("RemoteTradeId, OrderId", "(not used)", "shared-order-book and order references"),
)


def porting(ctx: PageContext) -> str:
    de, es = ctx.de, ctx.es
    day = _R(ctx.results).m("market.volume_per_day").window.end
    intra = de.gate_closure_rule(day, Scope.INTRAZONAL).offset_minutes
    within = de.gate_closure_rule(day, Scope.CONTROL_AREA).offset_minutes

    def products(spec: MarketSpec) -> str:
        single = ", ".join(f"{m} min" for m in spec.product_minutes(day))
        blocks = " + blocks" if spec.block_leg_minutes(day) else ""
        return single + blocks

    def halts(spec: MarketSpec) -> str:
        parts = []
        for halt in spec.auction_halts:
            if not halt.applies_to(day):
                continue
            if halt.halts_continuous:
                what = "all trading"
            elif halt.halted_scopes:
                what = ", ".join(SCOPE_LABELS[s] for s in halt.halted_scopes) + " only"
            else:
                what = "nothing halted"
            parts.append(f"{halt.name} {halt.start_local:%H:%M}-{halt.end_local:%H:%M} ({what})")
        return ", ".join(parts) or "none"

    def opening(spec: MarketSpec) -> str:
        o = spec.contract_opening
        return f"D{o.day_offset} {o.local_time:%H:%M}" if o else "not configured (no source)"

    comparison = table(
        ["Rule", es.name, de.name],
        [
            ["Venue", es.venue, de.venue],
            ["Market time", es.timezone, de.timezone],
            ["Products", products(es), products(de)],
            *(
                [
                    f"Gate closure, {SCOPE_LABELS[s]}",
                    _rule_minutes(es, s, day),
                    _rule_minutes(de, s, day),
                ]
                for s in (Scope.CROSS_ZONAL, Scope.INTRAZONAL, Scope.CONTROL_AREA)
            ),
            ["IDA halts", halts(es), halts(de)],
            ["Contract opening", opening(es), opening(de)],
            [
                "Imbalance",
                f"{es.imbalance.settlement_period_minutes} min, {es.imbalance.price_source}",
                f"{de.imbalance.settlement_period_minutes} min, {de.imbalance.price_source}",
            ],
        ],
    )
    lines = [
        "# Porting to Germany",
        "",
        "The engine is market-agnostic: market rules live in `config/markets/*.yaml`, venue "
        "files map onto one canonical schema through an adapter, and the replay, ledger, "
        "strategy and statistics read only the canonical schema and the MarketSpec. This note "
        "says what changes for DE-LU and what is still missing.",
        "",
        f"## Market rules on {day} (`config/markets/{de.zone.lower()}.yaml`)",
        "",
        comparison,
        "",
        f"Sources, all read on {GERMAN_SOURCES_READ_ON} and cited in "
        "[reports/qa.md](../reports/qa.md), "
        "section 16:",
        "",
        f"- Gate closures within Germany and the trade file: EPEX SPOT, *sFTP server file "
        f"specifications* (March 2026 release), section 2.4.3, Continuous_Trades file, column "
        f"TradePhase: continuous until {intra} minutes before delivery, then trading within "
        f"one control area until {within} minutes before (<{EPEX_SPEC_URL}>).",
        f"- Cross-zonal gate closure: ACER Decision 11/2025 of 19 December 2025 moves it to 30 "
        "minutes from 1 January 2026 under Article 8(1) of Regulation (EU) 2019/943 as amended "
        "by Regulation (EU) 2024/1747, border by border and subject to derogations "
        f"(<{ACER_GCT_URL}>). The spec keeps the SPEC's parameter until a border's switch is "
        "confirmed.",
        "- IDA halts: NEMO Committee, IDA information package, p. 4 "
        f"(<{NEMO_IDA_PACKAGE_URL}>). With "
        "several NEMOs in Germany, intrazonal continuous trading goes on. Cross-border "
        "allocation stops around each auction.",
        f"- Imbalance: reBAP, a symmetrical quarter-hourly price (<{REBAP_URL}>).",
        f"- Bidding-zone code: ENTSO-E Transparency Platform (<{EIC_URL}>).",
        "",
        "## The EPEX adapter (`src/gateclosure/adapters/epex.py`)",
        "",
        table(["EPEX column", "Canonical column", "Note"], [list(row) for row in EPEX_MAPPING]),
        "",
        "What differs from OMIE, and how the adapter handles it:",
        "",
        "- **Legs, not trades.** The file holds one row per leg. Legs with the same TradeId "
        "are paired. A leg alone has its counterparty in another market area or with another "
        "NEMO, which the file cannot distinguish: `is_cross_border` is null, and the "
        "intrazonal deadline, the later of the two possible ones, is used.",
        f"- **Scope from control areas.** Both legs in one control area: the {within}-minute "
        f"rule. In two German control areas: the {intra}-minute rule.",
        "- **MWh, not MW.** EPEX states that all volumes are MWh, so power is volume divided "
        "by the product's hours. OMIE's `Cantidad` is MW.",
        "- **UTC timestamps.** No fold disambiguation is needed, so the spec needs no contract "
        "opening time. None was found in a primary source.",
        "- **No agent or unit codes.** EPEX publishes neither, so the participant-flow phase "
        "cannot run on German data. Markouts by archetype stay Iberian.",
        "- **A partial view.** With several NEMOs, an EPEX file covers EPEX members' trades "
        "only, not the whole zone's continuous market.",
        "- **Flag codes.** `UserDefinedBlock` is Y or N, as EPEX specifies for the same "
        "column of its historical orders file. Any other value is rejected. `SelfTrade` has "
        "three states (yes, no, not determinable) but no published codes: Y/N are read as "
        "yes/no, anything else as unknown.",
        "",
        "## The quarter-hour ledger (`src/gateclosure/replay/ledger.py`)",
        "",
        "German products overlap: an hour, its two half-hours and its four quarter-hours trade "
        "side by side, plus blocks. The ledger books every fill as quarter-hour legs (an hour "
        "is four legs, a half-hour two, a block as many as it spans) at the fill's power, and "
        "reads positions as of t from fills before t only. Gate closure comes from the "
        "MarketSpec by scope: once an hour has closed, its quarter-hours can still be traded "
        f"until their own gate closures, and within one control area until {within} minutes before "
        "delivery. `tests/test_germany.py` checks this on a synthetic fixture with "
        "overlapping products, a block, a lone leg and a DST day.",
        "",
        "## What is needed to run Germany for real",
        "",
        "1. Licensed EPEX Continuous_Trades files under `data/raw/` (never committed, the "
        "downloader does not fetch paid data).",
        "2. A store build that reads them with `read_continuous_trades` and "
        '`EpexTradesAdapter(load_market_spec("DE_LU"))`.',
        "3. Day-ahead prices for DE-LU (ENTSO-E, with `ENTSOE_TOKEN`) and reBAP for "
        "settlement instead of the Iberian proxy.",
        "4. A decision on the cross-zonal gate closure per border once the derogations are known.",
    ]
    return "\n".join(lines).rstrip() + "\n"


# Writing ---------------------------------------------------------------------------------------


def render_all(ctx: PageContext) -> dict[str, str]:
    """Page path (relative to the repository root) -> markdown."""
    return {
        "README.md": readme(ctx),
        "docs/desk_memo.md": desk_memo(ctx),
        "docs/methodology.md": methodology(ctx),
        "docs/limitations.md": limitations(ctx),
        "docs/porting_to_germany.md": porting(ctx),
    }


def write_pages(ctx: PageContext, root: Path) -> list[Path]:
    written = []
    for rel, text in render_all(ctx).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        written.append(path)
    return written


def render_readme_pngs(ctx: PageContext, *, width: int, height: int, scale: float) -> list[Path]:
    """Static images of the README charts that exist only as HTML (needs a Chromium browser)."""
    out = []
    figures = ctx.reports_dir / "figures"
    for chart in README_CHARTS:
        page = figures / f"{chart.name}.html"
        if page.exists():
            fig = charts.figure_from_html(page)
            out.append(
                charts.save_png(
                    fig, figures / f"{chart.name}.png", width=width, height=height, scale=scale
                )
            )
    return out
