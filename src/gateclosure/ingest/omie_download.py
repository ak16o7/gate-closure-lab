"""Download plan for the OMIE window: monthly trade ZIPs first, then daily price files.

Re-fetch policy (SPEC 4, Phase 1): a stored file is fetched again only if it is the newest
trades month (it grows daily) or an incomplete month (a session day is missing). Files that
were missing (404 or HTML) are always retried.
"""

import datetime as dt
import re
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from gateclosure.ingest.downloader import Outcome, PoliteDownloader
from gateclosure.ingest.sources import (
    FileRequest,
    SourceSpec,
    month_end,
    plan_requests,
    with_version,
)

TRADES = "trades"
DAILY_DATASETS = ("precios_pibcic", "marginalpdbc", "marginalpibc")
# Fetched only for the configured validation days, not the whole window.
SAMPLE_DATASETS = ("pibcic_tot",)
# Registers that OMIE overwrites in place: one copy per fetch date (Phase 4 archetypes).
SNAPSHOT_DATASETS = ("lista_unidades", "lista_agentes")
_SESSION_MEMBER = re.compile(r"^trades_(\d{8})\.1$")


def session_days_in_zip(path: Path) -> list[dt.date]:
    """Session dates of the daily members `trades_YYYYMMDD.1` in a monthly ZIP."""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
    days = [
        dt.datetime.strptime(m.group(1), "%Y%m%d").date()  # noqa: DTZ007 - a date, not a time
        for name in names
        if (m := _SESSION_MEMBER.match(name))
    ]
    return sorted(days)


def is_complete_month(path: Path, month: dt.date) -> bool:
    days = set(session_days_in_zip(path))
    last = month_end(month)
    expected = {month + dt.timedelta(days=i) for i in range((last - month).days + 1)}
    return expected <= days


@dataclass
class DownloadSummary:
    outcomes: dict[str, Outcome] = field(default_factory=dict)
    latest_session: dt.date | None = None

    def count(self, outcome: Outcome) -> int:
        return sum(1 for o in self.outcomes.values() if o is outcome)


def _fetch_all(
    downloader: PoliteDownloader,
    requests: Iterable[tuple[FileRequest, bool]],
    summary: DownloadSummary,
    log: Callable[[str], None],
    max_version: int = 1,
) -> None:
    for request, force in requests:
        request, outcome = _fetch_versions(downloader, request, force, max_version)
        summary.outcomes[request.relpath] = outcome
        if outcome is not Outcome.CACHED:
            log(f"{outcome.value:<10} {request.relpath}")


def _fetch_versions(
    downloader: PoliteDownloader, request: FileRequest, force: bool, max_version: int
) -> tuple[FileRequest, Outcome]:
    """Fetch version 1, or the first later version that exists when version 1 is missing.

    A cached copy of any version counts as cached. A failure (network or server error)
    stops the search, so an outage is never mistaken for a missing file.
    """
    if max_version == 1:
        return request, downloader.fetch(request, force=force)
    versions = [with_version(request, v) for v in range(1, max_version + 1)]
    if not force:
        for candidate in versions:
            if downloader.is_cached(candidate):
                return candidate, Outcome.CACHED
    for candidate in versions:
        outcome = downloader.fetch(candidate, force=force)
        if outcome is not Outcome.MISSING:
            return candidate, outcome
    return request, Outcome.MISSING


def download_trades(
    downloader: PoliteDownloader,
    source: SourceSpec,
    start: dt.date,
    today: dt.date,
    summary: DownloadSummary,
    log: Callable[[str], None],
) -> None:
    requests = plan_requests(source, TRADES, start, today)
    stored = [r for r in requests if downloader.is_cached(r)]
    newest_stored = stored[-1].relpath if stored else None
    plan: list[tuple[FileRequest, bool]] = []
    for request in requests:
        cached = downloader.is_cached(request)
        incomplete = cached and not is_complete_month(
            downloader.local_path(request), request.period_start
        )
        plan.append((request, request.relpath == newest_stored or incomplete))
    _fetch_all(downloader, plan, summary, log)

    sessions = [
        day
        for request in requests
        if downloader.is_cached(request)
        for day in session_days_in_zip(downloader.local_path(request))
    ]
    summary.latest_session = max(sessions) if sessions else None


def download_window(
    downloader: PoliteDownloader,
    source: SourceSpec,
    *,
    start: dt.date,
    today: dt.date,
    end: dt.date | None = None,
    datasets: Iterable[str] = (TRADES, *DAILY_DATASETS, *SAMPLE_DATASETS, *SNAPSHOT_DATASETS),
    sample_days: Iterable[dt.date] = (),
    log: Callable[[str], None] = lambda _: None,
) -> DownloadSummary:
    """Fetch trades from the session before `start`, then daily files up to the last delivery.

    Without `end`, daily files run to the latest trades session + 1 day (the last delivery
    date that session trades).
    """
    wanted = set(datasets)
    summary = DownloadSummary()
    if TRADES in wanted:
        download_trades(downloader, source, start - dt.timedelta(days=1), today, summary, log)
    last = end or (
        summary.latest_session + dt.timedelta(days=1) if summary.latest_session else None
    )
    daily = [d for d in DAILY_DATASETS if d in wanted]
    if daily and last is None:
        log("no trades session found and no --end given; skipping daily files")
    elif last is not None:
        for dataset in daily:
            plan = [(r, False) for r in plan_requests(source, dataset, start, last)]
            _fetch_all(downloader, plan, summary, log, source.datasets[dataset].max_version)
    # Sample datasets cover fixed validation days, so they need no trades window.
    for dataset in SAMPLE_DATASETS:
        if dataset in wanted:
            plan = [
                (r, False)
                for d in sorted(sample_days)
                for r in plan_requests(source, dataset, d, d)
            ]
            _fetch_all(downloader, plan, summary, log, source.datasets[dataset].max_version)
    # Snapshots: at most one fetch per day; earlier copies are kept.
    for dataset in SNAPSHOT_DATASETS:
        if dataset in wanted:
            _fetch_all(
                downloader,
                [(r, False) for r in plan_requests(source, dataset, today, today)],
                summary,
                log,
            )
    return summary
